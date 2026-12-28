import logging
from functools import partial

from c2corg_api import DBSession
from c2corg_api.emails.email_service import get_email_service
from c2corg_api.httpexceptions import HTTPInternalServerError
from c2corg_api.models.cache_version import update_cache_version
from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.user import Purpose, User
from c2corg_api.schemas.base import DROP, Schema, body_validator
from c2corg_api.schemas.types import Bool, OneOf, Str, email_check, function_check
from c2corg_api.schemas.user import FORUM_USERNAME_LENGTH, forum_username_check
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.security.discourse_client import get_discourse_client
from c2corg_api.views.resource import write
from c2corg_api.views.user import (
    MINIMUM_PASSWORD_LENGTH,
    PASSWORD_STRENGTH_ERROR,
    VALIDATION_EXPIRE_DAYS,
    end_other_sessions,
    is_password_strong_enough,
    is_unused_user_attribute,
    send_account_notice,
)
from c2corg_api.web.responses import Empty
from c2corg_api.web.responses.users import AccountChanges

log = logging.getLogger(__name__)


class UpdatePreferredLangSchema(Schema):
    lang: OneOf(default_langs)


@write(
    validators=[body_validator(UpdatePreferredLangSchema)],
    permission='authenticated',
    json=True,
)
def update_preferred_language(request):
    userid = request.authenticated_userid
    user = DBSession.get(User, userid)
    user.lang = request.validated['lang']
    return {}


class UpdateAccountSchema(Schema):
    email: Str(
        checks=[
            email_check,
            function_check(
                partial(is_unused_user_attribute, 'email'), 'Already used email'
            ),
        ]
    ) = DROP
    name: Str(min_length=3) = DROP
    forum_username: Str(
        **FORUM_USERNAME_LENGTH,
        checks=[
            forum_username_check,
            function_check(
                partial(is_unused_user_attribute, 'forum_username', lowercase=True),
                'Already used forum name',
            ),
        ],
    ) = DROP
    # Verifies an *existing* credential, so it must accept whatever was
    # valid when the account was created (e.g. under a looser, older
    # policy) - just needs to be non-empty, not held to today's policy.
    currentpassword: Str(min_length=1)
    # A *new* password being set: held to the current policy.
    newpassword: Str(
        min_length=MINIMUM_PASSWORD_LENGTH,
        checks=[function_check(is_password_strong_enough, PASSWORD_STRENGTH_ERROR)],
    ) = DROP

    is_profile_public: Bool = DROP


def get_user(request):
    """Return the authenticated user."""
    return DBSession.get(User, request.authenticated_userid)


@write(
    validators=[body_validator(UpdateAccountSchema)],
    permission='authenticated',
    json=True,
)
def update_account(request):
    user = get_user(request)
    validated = request.validated

    result = {}

    # Before all, check whether the user knows the current password
    current_password = validated['currentpassword']
    if not user.validate_password(current_password):
        request.errors.add('body', 'currentpassword', 'Invalid password')
        return

    sync_sso = False

    # update password if a new password is provided
    if 'newpassword' in validated:
        user.password = validated['newpassword']

    # start email validation procedure if a new email is provided
    email_link = None
    if 'email' in validated and validated['email'] != user.email:
        user.email_to_validate = validated['email']
        nonce = user.update_validation_nonce(
            Purpose.change_email, VALIDATION_EXPIRE_DAYS
        )
        email_service = get_email_service(request)
        settings = request.registry.settings
        link = settings['mail.validate_change_email_url_template'].format('#', nonce)
        email_link = link
        result['email'] = validated['email']
        result['sent_email'] = True
        sync_sso = True

    update_search_index = False
    if 'name' in validated:
        user.name = validated['name']
        result['name'] = user.name
        update_search_index = True
        sync_sso = True

    if 'forum_username' in validated:
        user.forum_username = validated['forum_username']
        result['forum_username'] = user.forum_username
        update_search_index = True
        sync_sso = True

    if 'is_profile_public' in validated:
        user.is_profile_public = validated['is_profile_public']

    # Synchronize everything except the new email (still stored
    # in the email_to_validate attribute while validation is pending).
    if sync_sso:
        try:
            client = get_discourse_client(request.registry.settings)
            client.sync_sso(user)
        except Exception as e:
            log.error('Error syncing the account with the forum: %s', e, exc_info=True)
            raise HTTPInternalServerError('Error with Discourse') from e

    try:
        DBSession.flush()
    except Exception as e:
        log.warning('Error persisting user', exc_info=True)
        raise HTTPInternalServerError('Error persisting user') from e

    if 'newpassword' in validated:
        # this session stays, the others end
        end_other_sessions(request, user, keep=request.authorization.token)

    if email_link:
        email_service.send_change_email_confirmation(user, link)
        # the current address learns it too: the change may not be the user's
        send_account_notice(request, user, 'send_email_change_requested')

    if 'newpassword' in validated:
        send_account_notice(request, user, 'send_password_changed')

    if update_search_index:
        # when user name changes, the search index has to be updated
        notify_es_syncer(request.registry.queue_config)

        # also update the cache version of the user profile
        update_cache_version(user.profile)

    return result


def read_account(request):
    user = get_user(request)
    return {
        'email': user.email,
        'name': user.name,
        'forum_username': user.forum_username,
        'is_profile_public': user.is_profile_public,
    }


# their answers, for the OpenAPI document (web.openapi.document_responses)
update_account.response_schema = AccountChanges
update_preferred_language.response_schema = Empty
