import datetime
import logging
from functools import partial
from types import SimpleNamespace
from typing import Any

import requests
from pydantic import BaseModel, Field
from sqlalchemy.sql.expression import and_, func

from c2corg_api.config import asbool
from c2corg_api.emails.email_service import get_email_service
from c2corg_api.httpexceptions import (
    HTTPForbidden,
    HTTPInternalServerError,
)
from c2corg_api.models import DBSession
from c2corg_api.models.document import DocumentLocale
from c2corg_api.models.user import (
    NONCE_FORMAT,
    PasswordUtil,
    Purpose,
    User,
    hash_nonce,
)
from c2corg_api.models.user_profile import UserProfile
from c2corg_api.schemas.base import DROP, Schema, body_validator
from c2corg_api.schemas.types import Bool, Str, email_check
from c2corg_api.schemas.user import (
    UserCreateSchema,
    user_create_schema,
    user_schema,
)
from c2corg_api.search.notify_sync import (
    notify_es_syncer,
    run_on_successful_transaction,
)
from c2corg_api.security.discourse_client import get_discourse_client
from c2corg_api.security.rate_limiting import (
    account_recovery_limited,
    login_retry_after,
    rate_limited,
    release_login_attempt,
    reserve_login_attempt,
    too_many_requests,
)
from c2corg_api.security.roles import (
    log_validated_user_i_know_what_i_do,
    remove_token,
    renew_token,
    revoke_tokens,
    token_expire,
    try_login,
)
from c2corg_api.views import (
    to_json_dict,
)
from c2corg_api.views.document import create_new_version
from c2corg_api.views.forum import in_background
from c2corg_api.views.resource import write
from c2corg_api.views.validation import validate_required_json_string
from c2corg_api.web import examples
from c2corg_api.web.responses import Empty
from c2corg_api.web.responses.users import (
    DiscourseRedirect,
    Login,
    Logout,
    NewAccount,
    Null,
)

log = logging.getLogger(__name__)

ENCODING = 'UTF-8'
VALIDATION_EXPIRE_DAYS = 3
# a password reset is asked right before it is used
PASSWORD_RESET_EXPIRE_DAYS = 1
# The CNIL recommendation on passwords (deliberation 2022-100) asks, for an
# authentication by password alone, for at least 12 characters mixing
# lowercase and uppercase letters, digits and special characters (see
# is_password_strong_enough() below).
MINIMUM_PASSWORD_LENGTH = 12

PASSWORD_STRENGTH_ERROR = (
    f'Password must be at least {MINIMUM_PASSWORD_LENGTH} characters long and '
    'contain a lowercase letter, an uppercase letter, a digit and a special '
    'character'
)


def is_password_strong_enough(password):
    """Check the complexity of a new password.

    Simple complexity check for newly created/changed passwords: at
    least one lowercase letter, one uppercase letter, one digit and one
    special (non-alphanumeric, non-space) character. Not applied to
    existing passwords (login, "current password" checks) - only to
    passwords being set, so it never locks out an account created under
    a looser policy.
    """
    has_lower = any(c.islower() for c in password)
    has_upper = any(c.isupper() for c in password)
    has_digit = any(c.isdigit() for c in password)
    has_special = any(not c.isalnum() and not c.isspace() for c in password)
    return has_lower and has_upper and has_digit and has_special


def is_valid_email(email):
    """Check if a string is a valid email."""
    return email_check(email) is None


def validate_json_password(request, require_strength=True, **kwargs):
    """Check if the password was given and encodes it.

    This is done here as the password is not an SQLAlchemy field. In addition, we can
    ensure the password is not leaked in the validation error messages.

    `require_strength` gates the length/complexity checks: only a
    password being *set* (registration, reset) should be held to the
    current policy. It must stay off for login, otherwise accounts
    created under an older, looser policy get locked out even though
    their password is correct - see partial() usage on the login view
    below.
    """
    if 'password' not in request.json:
        request.errors.add('body', 'password', 'Required')
        return

    password = request.json['password']
    if not isinstance(password, str):
        # a 400 without the value, unless the schema of the body answered it
        # (a 422: login)
        if not any(
            list(e.get('loc', ()))[1:2] == ['password'] for e in request.invalid
        ):
            request.errors.add('body', 'password', 'Invalid')
        return
    if require_strength and len(password) < MINIMUM_PASSWORD_LENGTH:
        request.errors.add('body', 'password', 'Password too short')
        return
    if require_strength and not is_password_strong_enough(password):
        request.errors.add('body', 'password', PASSWORD_STRENGTH_ERROR)
        return

    try:
        # We receive a unicode string. The hashing function used
        # later on requires plain string otherwise it raises
        # the "Unicode-objects must be encoded before hashing" error.
        request.validated['password'] = password.encode(ENCODING)
    except Exception:
        request.errors.add('body', 'password', 'Invalid')


def is_unused_user_attribute(attrname, value, lowercase=False):
    attr = getattr(User, attrname)
    query = DBSession.query(User)
    if lowercase:
        query = query.filter(func.lower(attr) == value.lower())
    else:
        query = query.filter(attr == value)
    return query.count() == 0


def validate_unique_attribute(attrname, request, lowercase=False, **kwargs):
    """Check if the given attribute is unique."""
    if attrname in request.json:
        value = request.json[attrname]
        if is_unused_user_attribute(attrname, value, lowercase=lowercase):
            request.validated[attrname] = value
        else:
            request.errors.add('body', attrname, 'already used ' + attrname)


def validate_username(request, **kwargs):
    """Check and normalize the username.

    Checks username is set, strips leading/trailing whitespaces,
    checks unicity and if an email, that it matches the provided email.
    """
    if 'username' not in request.json:
        request.errors.add('body', 'username', 'Required')
        return

    username = request.json['username'].strip()
    if not username:
        request.errors.add(
            'body', 'username', 'Username cannot be empty or whitespaces'
        )
        return

    if not is_unused_user_attribute('username', username, lowercase=True):
        request.errors.add('body', 'username', 'This username already exists')

    # Check that the username is not an email,
    # or that it is the same as the actual email.
    if 'email' in request.json:
        email = request.json['email']
        if is_valid_email(username) and email != username:
            request.errors.add(
                'body',
                'username',
                'An email address used as username should be the same as the'
                + ' one used as the account email address.',
            )
            return

    request.validated['username'] = username


def validate_captcha(request, **kwargs):
    """Validate the recaptcha sent by UI."""
    settings = request.registry.settings
    if asbool(settings['skip.captcha.validation']):
        log.warning('Skipping captcha validation')
        return

    if 'captcha' not in request.json:
        request.errors.add('body', 'captcha', 'Missing captcha')
        return

    timeout = int(settings['url.timeout'])
    secret = settings['recaptcha.secret.key']
    captcha = request.json['captcha']

    url = 'https://www.google.com/recaptcha/api/siteverify'
    try:
        r = requests.post(
            url, timeout=timeout, data={'secret': secret, 'response': captcha}
        )

        response = r.json()
        if not response['success']:
            request.errors.add('body', 'captcha', 'Error, please retry')
            return

    except Exception:
        log.exception('Request error while checking captcha')
        # We want a notification and not a 500 to let the user immediately
        # resend a response.
        request.errors.add('body', 'captcha', 'Internal error, please retry')
        return


class UserRegisterSchema(UserCreateSchema):
    """The body of POST /users/register: the account, its password, a captcha."""

    # The password and the captcha are checked by their validators
    # (validate_json_password, validate_captcha): a missing one answers their
    # 400, as before. The schema lists them, for the OpenAPI document; it
    # answers a 422 to a captcha that is not a string. The password is not
    # checked by the schema (any value, a string in the document): a 422
    # would answer it back (its `input`), the validator answers a 400 without
    # it.
    password: Any = Field(
        DROP,
        description=f'Required: else 400. {PASSWORD_STRENGTH_ERROR}: else 400.',
        json_schema_extra={'type': 'string', 'minLength': MINIMUM_PASSWORD_LENGTH},
    )
    captcha: str = Field(
        DROP,
        description='The reCAPTCHA token of the UI. Required, unless the '
        'server skips the check (`skip.captcha.validation`): else 400.',
    )


@write(
    validators=[
        body_validator(UserRegisterSchema),
        validate_json_password,
        partial(validate_unique_attribute, 'email'),
        partial(validate_unique_attribute, 'forum_username', lowercase=True),
        validate_username,
        validate_captcha,
    ],
    json=True,
)
def register_user(request):
    user = user_create_schema.objectify(request.validated)
    user.password = request.validated['password']
    nonce = user.update_validation_nonce(Purpose.registration, VALIDATION_EXPIRE_DAYS)

    # Directly create the user profile, the document id of the profile
    # is the user id
    lang = user.lang
    user.profile = UserProfile(
        categories=['amateur'], locales=[DocumentLocale(lang=lang, title='')]
    )
    # Checkbox is mandatory on the frontend when registering
    # so we can store ToS acceptance.
    user.tos_validated = datetime.datetime.now(datetime.UTC)

    DBSession.add(user)
    try:
        DBSession.flush()
    except Exception as e:
        log.warning('Error persisting user', exc_info=True)
        raise HTTPInternalServerError('Error persisting user') from e

    # also create a version for the profile
    create_new_version(user.profile, user.id)

    # The user needs validation
    email_service = get_email_service(request)
    settings = request.registry.settings
    link = settings['mail.validate_register_url_template'].format('#', nonce)
    email_service.send_registration_confirmation(user, link)

    return to_json_dict(user, user_schema)


def validate_user_from_nonce(purpose, request, **kwargs):
    nonce = request.matchdict['nonce']
    if nonce is None:
        request.errors.add('querystring', 'nonce', 'missing nonce')
    elif not NONCE_FORMAT.fullmatch(nonce):
        # also refuses a stored hash given as a nonce
        request.errors.add('querystring', 'nonce', 'invalid nonce')
    else:
        now = datetime.datetime.now(datetime.UTC)
        user = (
            DBSession.query(User)
            .filter(
                and_(
                    User.validation_nonce == hash_nonce(nonce),
                    User.validation_nonce_expire > now,
                )
            )
            .first()
        )
        if user is None:
            request.errors.add('querystring', 'nonce', 'invalid nonce')
        elif not user.validate_nonce_purpose(purpose):
            request.errors.add('querystring', 'nonce', 'unexpected purpose')
        else:
            request.validated['user'] = user


class NewPassword(BaseModel):
    """The new password of an account, set with the link of the reset email."""

    # The body of POST /users/validate_new_password/{nonce}: no password
    # string, 422; validate_json_password then checks its strength (400).
    # Other keys are ignored. The length is not a constraint of the schema:
    # its 422 would answer the password back.
    password: str = Field(
        description=f'The new password. {PASSWORD_STRENGTH_ERROR}: else 400.',
        json_schema_extra={'minLength': MINIMUM_PASSWORD_LENGTH},
    )


class PasswordChangeRequest(BaseModel):
    """The account whose password was forgotten: a reset link is emailed."""

    # The body of POST /users/request_password_change: no email string, 422.
    # Other keys are ignored.
    email: str = Field(
        description='The email address of the account (spaces around it are '
        'removed). The answer is `{}` whatever the address: an email with a '
        'link is sent only to an account that can use it.',
    )


# Set a new password for a user who forgot theirs.
#
# This service allows to set a new password in case a user has forgotten
# their password. The expected nonce is the one generated by the
# `/users/request_password_change` service (see below).


@write(
    validators=[
        partial(validate_user_from_nonce, Purpose.new_password),
        validate_json_password,
    ],
    json=True,
    body=NewPassword,
)
def validate_new_password(request):
    user = request.validated['user']
    user.password = request.validated['password']
    # the reset is for whoever lost the password, maybe to someone else: no
    # session is kept, the new one starts below
    end_other_sessions(request, user)

    # The user was validated by the nonce so we can log in
    token = log_validated_user_i_know_what_i_do(user, request)

    if token:
        settings = request.registry.settings
        response = token_to_response(user, token, request)
        try:
            client = get_discourse_client(settings)
            r = client.redirect_without_nonce(user)
            response['redirect_internal'] = r
        except Exception:
            # Since only the password is changed, any error with discourse
            # must not prevent login and validation.
            log.error('Error logging into discourse for %d', user.id, exc_info=True)

        user.clear_validation_nonce()
        try:
            DBSession.flush()
        except Exception as e:
            log.warning('Error persisting user', exc_info=True)
            raise HTTPInternalServerError('Error persisting user') from e

        send_account_notice(request, user, 'send_password_changed')
        return response
    else:
        request.errors.status = 403
        request.errors.add('body', 'user', 'Login failed')
        return None


# This web-service is used when a user has forgotten their password.
#
# It will send out an email containing a link to a page on which the user can enter a
# new password. The new password is sent to the web-service
# `/users/validate_new_password/{nonce}` (see above).
#
# The answer is the same whatever the address (ASVS V2.5.7): no account, a
# blocked one (no email), one not validated yet (the link of the registration
# again). The email goes once the answer is sent: its time tells nothing either.


@rate_limited('account_recovery_email')
@write(
    validators=[partial(validate_required_json_string, 'email')],
    json=True,
    body=PasswordChangeRequest,
)
def request_password_change(request):
    # a pasted address often comes with a leading or trailing space
    email = request.validated['email'].strip()
    settings = request.registry.settings
    retry_after = account_recovery_limited(settings, email)
    if retry_after:
        raise too_many_requests(retry_after)

    user = DBSession.query(User).filter(User.email == email).first()
    if user is None or user.blocked:
        return {}

    if user.email_validated:
        nonce = user.update_validation_nonce(
            Purpose.new_password, PASSWORD_RESET_EXPIRE_DAYS
        )
        template = 'mail.request_password_change_url_template'
        send = 'send_request_change_password'
    else:
        nonce = user.update_validation_nonce(
            Purpose.registration, VALIDATION_EXPIRE_DAYS
        )
        template = 'mail.validate_register_url_template'
        send = 'send_registration_confirmation'

    try:
        DBSession.flush()
    except Exception as e:
        log.warning('Error persisting user', exc_info=True)
        raise HTTPInternalServerError('Error persisting user') from e

    link = settings[template].format('#', nonce)
    # plain values: the thread runs once the session of the request is closed
    recipient = SimpleNamespace(
        id=user.id, email=user.email, lang=user.lang, username=user.username
    )
    send = getattr(get_email_service(request), send)
    run_on_successful_transaction(
        partial(in_background, partial(_send_link, send, recipient, link))
    )
    return {}


def _send_link(send, recipient, link):
    """Send the email of a link, in the background: a failure is logged."""
    try:
        send(recipient, link)
    except Exception:
        log.warning('Error sending a link to %d', recipient.id, exc_info=True)


@write(validators=[partial(validate_user_from_nonce, Purpose.registration)], json=True)
def validate_register_email(request):
    user = request.validated['user']
    user.clear_validation_nonce()
    user.email_validated = True

    # the user profile can be indexed once the account is confirmed
    notify_es_syncer(request.registry.queue_config)

    # Synchronizing to Discourse is unnecessary as it will be done
    # during the redirect_without_nonce call below.

    # The user was validated by the nonce so we can log in
    token = log_validated_user_i_know_what_i_do(user, request)

    if token:
        response = token_to_response(user, token, request)
        settings = request.registry.settings
        try:
            client = get_discourse_client(settings)
            r = client.redirect_without_nonce(user)
            response['redirect_internal'] = r
        except Exception as e:
            # Any error with discourse must prevent login and validation
            log.error('Error logging into discourse for %d', user.id, exc_info=True)
            raise HTTPInternalServerError('Error with Discourse') from e

        try:
            DBSession.flush()
        except Exception as e:
            log.warning('Error persisting user', exc_info=True)
            raise HTTPInternalServerError('Error persisting user') from e

        return response
    else:
        request.errors.status = 403
        request.errors.add('body', 'user', 'Login failed')
        return None


def send_account_notice(request, user, notice):
    """Send a notice of a change of the account, without failing the change."""
    # notice: a send_* method of the email service (ASVS V2.5.5, V6.3.7)
    try:
        getattr(get_email_service(request), notice)(user)
    except Exception:
        log.warning('Error sending %s for %d', notice, user.id, exc_info=True)


def own_token(request, user):
    """Return the token of the request if it is the user's, else None."""
    if request.authorization is None or request.authenticated_userid != user.id:
        return None
    return request.authorization.token


def end_other_sessions(request, user, keep=None):
    """End the sessions of the user but the one to keep, on the forum too."""
    # after a change of the password or the email (ASVS V3.3.3): the sessions
    # opened before, maybe by whoever knew the old one, end. The forum keeps
    # its own sessions: all closed, the next forum login goes through the SSO.
    revoke_tokens(user.id, keep)
    try:
        get_discourse_client(request.registry.settings).logout(user.id)
    except Exception:
        # an error with the forum must not prevent the change
        log.warning('Error logging out of discourse for %d', user.id, exc_info=True)


@write(validators=[partial(validate_user_from_nonce, Purpose.change_email)], json=True)
def validate_change_email(request):
    user = request.validated['user']
    user.clear_validation_nonce()
    user.email = user.email_to_validate
    user.email_to_validate = None
    end_other_sessions(request, user, keep=own_token(request, user))

    # Synchronize the new email (and other parameters)
    try:
        client = get_discourse_client(request.registry.settings)
        client.sync_sso(user)
    except Exception as e:
        log.error('Error syncing the email with the forum: %s', e, exc_info=True)
        raise HTTPInternalServerError('Error with Discourse') from e

    try:
        DBSession.flush()
    except Exception as e:
        log.warning('Error persisting user', exc_info=True)
        raise HTTPInternalServerError('Error persisting user') from e

    # no login since user is supposed to be already logged in


class LoginSchema(Schema):
    username: Str()
    password: Str()
    accept_tos: Bool = False
    # "remember me": a token of 14 days, renewable; else of a day
    remember: Bool = True
    # signed in from the installed app (PWA): the session lasts longer
    installed: Bool = False


def token_to_response(user, token, request):
    roles = ['moderator'] if user.moderator else []
    return {
        'token': token.value,
        'username': user.username,
        'name': user.name,
        'forum_username': user.forum_username,
        'expire': int(token.expire.timestamp()),
        'roles': roles,
        'id': user.id,
        'lang': user.lang,
        # read at sign-in and renewal: no request more (#2694)
        'ui_preferences': user.ui_preferences,
    }


def _matching_password(user, password):
    """Return the password as given, or stripped if only that one matches."""
    # A password may legitimately start or end with a space (it is not
    # stripped when set), so the password as given is tried first. The
    # stripped one is a fallback for a space added by a copy and paste.
    stripped = password.strip()
    if (
        stripped != password
        and not user.validate_password(password)
        and user.validate_password(stripped)
    ):
        return stripped
    return password


@rate_limited('login_failures')
@write(
    validators=[
        body_validator(LoginSchema),
        partial(validate_json_password, require_strength=False),
    ],
    json=True,
)
def login_user(request):
    # registration strips usernames and refuses spaces in emails, so a
    # leading or trailing space only comes from a paste or an autocomplete
    username = request.validated['username'].strip()
    password = request.validated['password']
    accept_tos = request.validated['accept_tos']
    user = DBSession.query(User).filter(User.username == username).first()

    # try to use the username as email if we didn't find the user
    if user is None and is_valid_email(username):
        user = DBSession.query(User).filter(User.email == username).first()

    settings = request.registry.settings
    account = f'user:{user.id}' if user is not None else f'name:{username.lower()}'
    # counted before the password is checked, released if it is right
    if not reserve_login_attempt(settings, account):
        raise too_many_requests(
            login_retry_after(settings, account), 'Too many failed logins'
        )

    if user is not None:
        password = _matching_password(user, password)
    remember = request.validated['remember']
    installed = request.validated['installed']
    if user is not None:
        token = try_login(user, password, request, remember, installed)
    else:
        # the time of a check, as for an account: an unknown name answers
        # no faster (ASVS V2.2.2)
        PasswordUtil.check_without_account(password)
        token = None
    if token:
        release_login_attempt(settings, account)
        # Check if the user has validated Terms of Service, if not,
        # return a 403 with an explicit message that can be caught
        # by the frontend
        if user.tos_validated is None and accept_tos is not True:
            raise HTTPForbidden('Terms of Service need to be accepted')

        # If the user has not validated Terms of Service, but the request
        # sends the accept field, store it in the database
        if user.tos_validated is None and accept_tos is True:
            try:
                DBSession.execute(
                    User.__table__.update()
                    .where(User.id == user.id)
                    .values(tos_validated=datetime.datetime.now(datetime.UTC))
                )
                DBSession.flush()
            except Exception as e:
                log.warning('Error persisting user', exc_info=True)
                raise HTTPInternalServerError('Error persisting user') from e

        response = token_to_response(user, token, request)
        if 'discourse' in request.json:
            client = get_discourse_client(settings)
            try:
                if 'sso' in request.json and 'sig' in request.json:
                    sso = request.json['sso']
                    sig = request.json['sig']
                    redirect = client.redirect(user, sso, sig)
                    response['redirect'] = redirect
                else:
                    r = client.redirect_without_nonce(user)
                    response['redirect_internal'] = r
            except Exception:
                # Any error with discourse should not prevent login
                log.warning(
                    'Error logging into discourse for %d', user.id, exc_info=True
                )
        return response
    else:
        # the reserved attempt stays counted: a failure
        request.errors.status = 401
        request.errors.add('body', 'user', 'Login failed')
        return None


class DiscourseRedirectSchema(Schema):
    """Signed payload Discourse sent to the UI's `/auth-sso` page."""

    sso: Str()
    sig: Str()


# Answer a Discourse SSO handshake for an already logged-in user."""
#
# # The browser asks the forum for a nonce (`<forum>/session/sso`), gets
# # sent to the UI's `/auth-sso` page with the signed `sso`/`sig` payload,
# # and the UI exchanges it here for the signed `sso_login` URL to send the
# # browser to. Discourse binds the nonce to the browser session that asked
# # for it (`discourse_connect_csrf_protection`), so a nonce requested
# # server-side (see `redirect_without_nonce`) can't open a forum session
# # in the browser.


@write(
    validators=[body_validator(DiscourseRedirectSchema)],
    permission='authenticated',
    json=True,
)
def discourse_redirect(request):
    """Return the signed `sso_login` URL to send the browser to."""
    user = DBSession.get(User, request.authenticated_userid)
    client = get_discourse_client(request.registry.settings)
    sso = request.validated['sso']
    sig = request.validated['sig']
    return {'redirect': client.redirect(user, sso, sig)}


@write(permission='authenticated', json=False)
def renew_login(request):
    userid = request.authenticated_userid
    user = DBSession.query(User).filter(User.id == userid).first()
    token = renew_token(user, request)
    if token:
        return token_to_response(user, token, request)
    else:
        raise HTTPInternalServerError('Error renewing token')


@write(permission='authenticated', json=True)
def logout_user(request):
    userid = request.authenticated_userid
    result = {'user': userid}
    remove_token(request.authorization.token)
    # The forum session of the browser is closed by the UI, as the forum's own
    # sign out does: the admin log_out of Discourse would close the forum
    # sessions of the user on all their devices. `discourse` in the body (UIs
    # before this change) is ignored. The forum sessions are closed everywhere
    # only when the password or the email changes, and when the last token of
    # the user expires (jobs/purge_expired_tokens.py).
    return result


def read_token(request):
    """Return the user and the expiry of the token of the request."""
    # For the other services sharing the tokens (c2c_tracking): the signature
    # of a token is not enough, it may have been revoked (logout, renewal) or
    # its user blocked. The token was checked before this view (401, 403).
    expire = token_expire(request.authorization.token)
    return {'user': request.authenticated_userid, 'expire': int(expire.timestamp())}


# their answers, for the OpenAPI document (web.openapi.document_responses)
register_user.response_schema = NewAccount
validate_register_email.response_schema = Login
validate_new_password.response_schema = Login
login_user.response_schema = Login
renew_login.response_schema = Login
request_password_change.response_schema = Empty
validate_change_email.response_schema = Null
logout_user.response_schema = Logout
discourse_redirect.response_schema = DiscourseRedirect
# the examples of their bodies, for the OpenAPI document (web.openapi)
register_user.body_examples = examples.REGISTER
login_user.body_examples = examples.LOGIN
