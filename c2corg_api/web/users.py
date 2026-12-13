"""The routes of the users: account, preferences, follows, blocks, login..."""
# The routes call the functions of views/ through web.handlers, as the
# document routes do (#2365).

from email.utils import formatdate
from typing import Annotated, Literal

from fastapi import Depends, Path, Query, Request
from fastapi.responses import JSONResponse, Response

from c2corg_api.views.user import (
    discourse_redirect,
    login_user,
    logout_user,
    read_token,
    register_user,
    renew_login,
    request_password_change,
    validate_change_email,
    validate_new_password,
    validate_register_email,
)
from c2corg_api.views.user_account import (
    read_account,
    update_account,
    update_preferred_language,
)
from c2corg_api.views.user_block import (
    read_blocked_user,
    read_blocked_users,
)
from c2corg_api.views.user_follow import (
    read_following,
    read_following_user,
)
from c2corg_api.views.user_mailinglists import read_mailinglists
from c2corg_api.views.user_partners import read_partners
from c2corg_api.views.user_preferences import (
    read_preferences,
)
from c2corg_api.views.user_removal import (
    REQUIRED_ROLE as REMOVALS_ROLE,
)
from c2corg_api.views.user_removal import (
    read_removal_requests,
    read_removal_requests_count,
)
from c2corg_api.views.user_ui_preferences import read_ui_preferences
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.checks import permission_check
from c2corg_api.web.documents import handler_arguments, include_handler_write
from c2corg_api.web.handlers import serve_read, typed_values
from c2corg_api.web.params import Id, Lang, Limit, Offset
from c2corg_api.web.responses.users import (
    Account,
    BlockedUsers,
    FeedPreferences,
    FollowedUsers,
    IsBlocked,
    IsFollowing,
    Mailinglists,
    Partners,
    RemovalRequests,
    RemovalRequestsCount,
    TokenInfo,
    UiPreferences,
)

User = Annotated[CurrentUser | None, Depends(current_user)]

JSON = ['application/json']


# the writes: (path, function, summary), POST, with the checks of the
# function's decorator (see web.documents.include_document_writes); the tokens
# and the Discourse SSO are the same as with Pyramid
WRITES = [
    ('/users/register', register_user, 'Create an account'),
    (
        '/users/validate_register_email/{nonce}',
        validate_register_email,
        'Confirm the email of a new account and log in',
    ),
    (
        '/users/request_password_change',
        request_password_change,
        'Send an email to reset a forgotten password',
    ),
    (
        '/users/validate_new_password/{nonce}',
        validate_new_password,
        'Set a new password from a reset email and log in',
    ),
    (
        '/users/validate_change_email/{nonce}',
        validate_change_email,
        'Confirm a new email address',
    ),
    ('/users/login', login_user, 'Log in'),
    ('/users/renew', renew_login, 'Renew your token'),
    ('/users/logout', logout_user, 'Log out'),
    ('/users/account', update_account, 'Update your account'),
    (
        '/users/update_preferred_language',
        update_preferred_language,
        'Set your preferred language',
    ),
    (
        '/users/discourse-redirect',
        discourse_redirect,
        'Get the URL that logs you in to the forum',
    ),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    methods = ['GET', 'HEAD']
    # a numeric id only, as the document routes (see web.documents)
    for path, endpoint, tag, summary in (
        ('/users/account', account, tags.ACCOUNT, 'Get your account'),
        ('/users/token', token, tags.ACCOUNT, 'Get the user and expiry of your token'),
        (
            '/users/preferences',
            preferences,
            tags.ACCOUNT,
            'Get the filters of your feed',
        ),
        (
            '/users/ui-preferences',
            ui_preferences,
            tags.ACCOUNT,
            'Get your UI preferences',
        ),
        (
            '/users/mailinglists',
            mailinglists,
            tags.ACCOUNT,
            'Get your mailing list subscriptions',
        ),
        ('/users/following', following, tags.USERS, 'List the users you follow'),
        (
            '/users/following-user/{id:int}',
            is_following_user,
            tags.USERS,
            'Tell whether you follow a user',
        ),
        (
            '/users/partners',
            partners,
            tags.USERS,
            'List the users of your recent outings',
        ),
        ('/users/blocked', blocked_users, tags.MODERATION, 'List the blocked users'),
        (
            '/users/blocked/{id:int}',
            is_blocked,
            tags.MODERATION,
            'Tell whether a user is blocked',
        ),
        (
            '/users/removals',
            removals,
            tags.MODERATION,
            'List the account removal requests',
        ),
        (
            '/users/removals/count',
            removals_count,
            tags.MODERATION,
            'Count the account removal requests not done yet',
        ),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=methods,
            operation_id=f'user_{endpoint.__name__}',
            summary=summary,
            tags=[tag],
        )
    for path, function, summary in WRITES:
        include_handler_write(
            app,
            path,
            'POST',
            function,
            *handler_arguments(function),
            tag=tags.ACCOUNT,
            summary=summary,
        )


def account(request: Request, user: User):
    """Return the account of the authenticated user."""
    return _not_cached(
        serve_read(request, user, [], read_account, permission='authenticated')
    )


def token(request: Request, user: User):
    """Return the user and the expiry of the token of the request."""
    return _not_cached(
        serve_read(request, user, [], read_token, permission='authenticated')
    )


def _not_cached(response):
    """Answer a read that no cache may keep."""
    # every read of this module: they answer what only the user (or a
    # moderator) may see, which no shared cache nor the browser should keep
    if isinstance(response, Response):
        return response
    # http_cache=0 of the Pyramid view
    now = formatdate(usegmt=True)
    headers = {
        'Cache-Control': 'max-age=0, must-revalidate, no-cache, no-store',
        'Expires': now,
        'Last-Modified': now,
        'Pragma': 'no-cache',
    }
    return JSONResponse(response, headers=headers)


def _checks(permission, content_types=None):
    # the content type and the permission are checked before the parameters,
    # as Cornice and Pyramid did
    check = permission_check(permission, content_types)
    return Annotated[None, Depends(check)]


PreferredLang = Annotated[
    Lang | None,
    Query(
        alias='pl',
        description='The locale of each document in this language if it exists, '
        'else in the best other one.',
    ),
]
UserId = Annotated[Id, Path(description='The user id.')]


def preferences(
    request: Request,
    user: User,
    _: _checks('authenticated'),
    lang: PreferredLang = None,
):
    """Return the feed filter preferences of the authenticated user."""
    validated = {'lang': lang}
    return _not_cached(
        serve_read(request, user, [typed_values(validated)], read_preferences)
    )


def ui_preferences(request: Request, user: User):
    """Return the UI preferences of the authenticated user, for all their devices."""
    # cached by the browser, asked again each time with its ETag (see the
    # view): not _not_cached
    return serve_read(
        request, user, [], read_ui_preferences, permission='authenticated'
    )


def mailinglists(request: Request, user: User):
    """Return the mailing list subscriptions of the authenticated user."""
    return _not_cached(
        serve_read(request, user, [], read_mailinglists, permission='authenticated')
    )


def following(
    request: Request,
    user: User,
    _: _checks('authenticated', JSON),
):
    """Return the users the authenticated user follows."""
    return _not_cached(serve_read(request, user, [], read_following))


def partners(
    request: Request,
    user: User,
    _: _checks('authenticated', JSON),
):
    """Return the users of the recent outings of the authenticated user."""
    return _not_cached(serve_read(request, user, [], read_partners))


def is_following_user(
    request: Request,
    user: User,
    _: _checks('authenticated', JSON),
    id: UserId,
):
    """Tell whether the authenticated user follows a user."""
    validated = {'id': id}
    return _not_cached(
        serve_read(request, user, [typed_values(validated)], read_following_user)
    )


def blocked_users(request: Request, user: User):
    """Return the blocked users."""
    return _not_cached(
        serve_read(
            request,
            user,
            [],
            read_blocked_users,
            permission='moderator',
            content_types=JSON,
        )
    )


def is_blocked(
    request: Request,
    user: User,
    _: _checks('moderator', JSON),
    id: UserId,
):
    """Tell whether a user is blocked."""
    validated = {'id': id}
    return _not_cached(
        serve_read(request, user, [typed_values(validated)], read_blocked_user)
    )


def removals(
    request: Request,
    user: User,
    status: Annotated[
        Literal['open', 'in_progress', 'validated', 'done', 'cancelled'] | None,
        Query(
            description='Only the requests of this status; open: in progress '
            'or validated, not done nor cancelled.'
        ),
    ] = None,
    offset: Annotated[
        Offset | None, Query(description='The first request, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the removal requests of the user accounts (for the moderators)."""
    # the permission is checked by the view: a moderator of the forum is not
    # necessarily one of the topoguide
    validated = {'status': status, 'offset': offset, 'limit': limit}
    return _not_cached(
        serve_read(
            request,
            user,
            [typed_values(validated)],
            read_removal_requests,
            permission='authenticated',
            content_types=JSON,
        )
    )


def removals_count(request: Request, user: User):
    """Return the number of removal requests not done yet (for the moderators)."""
    # the permission is checked by the view, as for the list
    return _not_cached(
        serve_read(
            request,
            user,
            [],
            read_removal_requests_count,
            permission='authenticated',
            content_types=JSON,
        )
    )


# read by the route inventory of the contract tests (routes.txt)
for _endpoint in (
    account,
    token,
    preferences,
    ui_preferences,
    mailinglists,
    following,
    is_following_user,
    partners,
):
    _endpoint.permission = 'authenticated'
# their answers, for the OpenAPI document (web.openapi.document_responses)
for _endpoint, _schema in (
    (account, Account),
    (token, TokenInfo),
    (preferences, FeedPreferences),
    (ui_preferences, UiPreferences),
    (mailinglists, Mailinglists),
    (following, FollowedUsers),
    (is_following_user, IsFollowing),
    (partners, Partners),
    (blocked_users, BlockedUsers),
    (is_blocked, IsBlocked),
    (removals, RemovalRequests),
    (removals_count, RemovalRequestsCount),
):
    _endpoint.response_schema = _schema
# the view checks the role: a moderator of the forum is not always one of the
# topoguide (shown in the OpenAPI document as `required_role`)
for _endpoint in (removals, removals_count):
    _endpoint.permission = 'authenticated'
    _endpoint.required_role = REMOVALS_ROLE
for _endpoint in (blocked_users, is_blocked):
    _endpoint.permission = 'moderator'
for _endpoint in (
    account,
    token,
    preferences,
    ui_preferences,
    mailinglists,
    following,
    is_following_user,
    partners,
    blocked_users,
    is_blocked,
    removals,
    removals_count,
):
    # described in the OpenAPI document (see web.openapi)
    _endpoint.described = True
