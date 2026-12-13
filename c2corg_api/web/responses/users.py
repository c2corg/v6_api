"""The answers of the user routes."""
# As the views build them: views.user (login, registration, tokens),
# views.user_account, views.user_preferences, views.user_mailinglists,
# views.user_follow, views.user_block, views.user_partners,
# views.user_removal, views.user_ui_preferences.

import datetime
import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, RootModel, create_model

from c2corg_api.models.account_removal import REASONS, SIDES, STATUSES
from c2corg_api.models.common.attributes import mailinglists
from c2corg_api.web.responses import Inline, RawAnswer, ResponseModel, uri
from c2corg_api.web.responses.documents import Document


class UiPreference(Inline):
    v: Any = Field(description='The value, any JSON but null.')
    t: datetime.datetime


class UiPreferences(RootModel[dict[str, UiPreference]]):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The UI preferences of the user, by key: the value and when the '
                'server stored it.'
            ),
        }
    )


class Null(RootModel[None]):
    """`null`: done."""


class Login(ResponseModel):
    """The token of a signed-in user, and the user."""

    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The token of a signed-in user, and the user. The token is sent '
                'as `Authorization: JWT token="<token>"` until `expire`; '
                '`POST /users/renew` gives a new one.'
            ),
        }
    )

    token: str = Field(description='The token (a JWT).')
    expire: int = Field(description='When the token expires, in seconds since 1970.')
    id: int = Field(description='The user id.')
    username: str = Field(description='The login name.')
    name: str = Field(description='The name shown on the site.')
    forum_username: str
    lang: str = Field(description='The language of the user.')
    roles: list[Literal['moderator']]
    ui_preferences: UiPreferences
    redirect: str = uri(
        'The forum address that opens the forum session: a login with '
        '`discourse`, `sso` and `sig`.',
        required=False,
    )
    redirect_internal: str | None = Field(
        None,
        description='The forum address that opens the forum session, without '
        'the handshake of the browser: a login with `discourse` (without `sso`), '
        'the validation of a registration or of a new password; null: no forum. '
        'Left out when the forum fails, but by the validation of a registration.',
        json_schema_extra={'format': 'uri'},
    )


class NewAccount(ResponseModel):
    """The account created, its email not validated yet."""

    id: int = Field(description='The user id.')
    username: str
    name: str
    forum_username: str
    email: str
    email_validated: bool
    moderator: bool


class Account(ResponseModel):
    """The account of the authenticated user."""

    email: str
    name: str
    forum_username: str
    is_profile_public: bool


class AccountChanges(ResponseModel):
    """What changed in the account: `{}` for a new password or profile visibility."""

    email: str = Field(
        None, description='The new email address, to validate with the link sent.'
    )
    sent_email: Literal[True] = Field(
        None, description='The link to validate the new address was sent.'
    )
    name: str = None
    forum_username: str = None


class TokenInfo(ResponseModel):
    """The user and the expiry of the token of the request."""

    user: int = Field(description='The user id.')
    expire: int = Field(description='When the token expires, in seconds since 1970.')


class Logout(ResponseModel):
    """The token of the request is revoked."""

    user: int = Field(description='The user id.')


class DiscourseRedirect(ResponseModel):
    redirect: str = uri('The forum address that opens the forum session.')


class FeedPreferences(ResponseModel):
    """The filter of the feed of the authenticated user."""

    followed_only: bool = Field(description='Only the changes of the followed users.')
    activities: list[str]
    langs: list[str]
    areas: list[Document] = Field(
        description='The areas, as the listings answer them, in the language asked.'
    )


Mailinglists = create_model(
    'Mailinglists',
    __base__=ResponseModel,
    __doc__='The mailing lists, and whether the user is subscribed to each.',
    **{re.sub(r'\W', '_', name): (bool, Field(alias=name)) for name in mailinglists},
)


class FollowedUsers(ResponseModel):
    following: list[Document] = Field(
        description='The profiles of the users followed, as the listings answer them.'
    )


class IsFollowing(ResponseModel):
    is_following: bool


class Partners(ResponseModel):
    partners: list[Document] = Field(
        description='The profiles of the users of the last outings of the user, '
        'the most recent first, as the listings answer them.'
    )


class BlockedUsers(ResponseModel):
    blocked: list[Document] = Field(
        description='The profiles of the blocked users, as the listings answer them.'
    )


class IsBlocked(ResponseModel):
    blocked: bool


Side = Literal[tuple(SIDES)]


class RemovalRoles(Inline):
    """The sides the authenticated user is a moderator of."""

    topoguide: bool
    forum: bool


class RemovalPerson(Inline):
    id: int = Field(description='The user id.')
    name: str | None = Field(description='The name; null: a user removed since.')


class RemovalActions(Inline):
    """What the authenticated user can do with the request."""

    validate_: list[Side] = Field(alias='validate')
    unvalidate: list[Side]
    update: bool
    cancel: bool


class RemovalEvent(Inline):
    action: Literal['create', 'validate', 'unvalidate', 'update', 'cancel', 'done']
    by: RemovalPerson | None = Field(description='null: the removal script.')
    at: datetime.datetime
    side: Side = Field(None, description='validate, unvalidate.')
    forum_url: str | None = Field(
        None, description='create, unvalidate, update, cancel.'
    )
    forum: Literal['deleted', 'merged', 'not_found'] = Field(
        None, description='done: what became of the forum account.'
    )
    topoguide: Literal['merged', 'not_found'] = Field(
        None, description='done: what became of the account.'
    )
    documents: list[int] = Field(None, description='done: the documents purged (spam).')


class RemovalRequest(ResponseModel):
    """A request to anonymize, merge or delete a user account."""

    id: int
    user_id: int = Field(description='The account to remove.')
    forum_id: int | None = Field(description='Its forum account; null: none found.')
    user_name: str
    user_forum_username: str
    reason: Literal[tuple(REASONS)]
    user_request_date: datetime.date | None = Field(
        description='When the user asked for it.'
    )
    executable_after: datetime.date
    target_user_id: int = Field(description='The account it goes to.')
    target_forum_id: int
    forum_url: str | None = Field(description='The discussion of the request.')
    created_at: datetime.datetime
    requested_by: RemovalPerson
    topoguide_validated_by: RemovalPerson | None
    topoguide_validated_at: datetime.datetime | None
    forum_validated_by: RemovalPerson | None
    forum_validated_at: datetime.datetime | None
    cancelled_by: RemovalPerson | None
    cancelled_at: datetime.datetime | None
    done_at: datetime.datetime | None
    status: Literal[tuple(STATUSES)]
    ready_at: datetime.datetime | None = Field(
        description='When a validated request can be processed; null: not validated.'
    )
    history: list[RemovalEvent] = Field(description='The actions, oldest first.')
    can: RemovalActions


class RemovalRequests(ResponseModel):
    """The removal requests, the open ones first, then the newest."""

    total: int = Field(description='All the requests of the status, for the pages.')
    removals: list[RemovalRequest]
    roles: RemovalRoles


class RemovalRequestsCount(ResponseModel):
    open: int = Field(description='The requests not done nor cancelled.')
    actionable: int = Field(description='The open requests the user can validate now.')
    roles: RemovalRoles


PWNED_RANGE = RawAnswer(
    description='The breached passwords whose SHA-1 starts with the prefix, as '
    'the [range API of Have I Been Pwned]'
    '(https://haveibeenpwned.com/API/v3#SearchingPwnedPasswordsByRange) answers '
    'them: a line `SUFFIX:COUNT` per password (the other 35 hexadecimal '
    'characters of its SHA-1, in upper case, and the times it was seen in a '
    'breach), lines separated by CRLF. Padded with lines of count 0, so that '
    'the size of the answer tells nothing.',
    media_type='text/plain',
    schema={
        'type': 'string',
        'examples': [
            '0018A45C4D1DEF81644B54AB7F969B88D65:10\r\n'
            '00D4F6E8FA6EECAD2A3AA415EEC418D38EC:0'
        ],
    },
)
