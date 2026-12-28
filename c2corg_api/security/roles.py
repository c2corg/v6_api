import datetime
import hashlib
import logging
import secrets
from typing import NamedTuple

import jwt as pyjwt
from sqlalchemy import and_, func, not_, select

from c2corg_api.httpexceptions import HTTPForbidden
from c2corg_api.models import DBSession
from c2corg_api.models.token import Token
from c2corg_api.models.user import User
from c2corg_api.security.discourse_client import discourse_enabled

log = logging.getLogger(__name__)

# The number of days after which a token is expired
CONST_EXPIRE_AFTER_DAYS = 14
# the lifetime of a token: "remember me" on the login, or not
REMEMBERED_LIFETIME = datetime.timedelta(days=CONST_EXPIRE_AFTER_DAYS)
SESSION_LIFETIME = datetime.timedelta(days=1)
# how long a renewed token stays valid, for the requests already sent with it
RENEWAL_GRACE = datetime.timedelta(minutes=1)
# the longest a session lasts from the login, renewals included (ASVS
# V3.3.2): then the user signs in again. Longer in the installed app (PWA).
MAX_SESSION_AGE = datetime.timedelta(days=90)
MAX_APP_SESSION_AGE = datetime.timedelta(days=365)


class IssuedToken(NamedTuple):
    """A new token, to answer: the database only keeps its hash."""

    value: str
    expire: datetime.datetime


def hash_token(token):
    """Return the hash of a token, as the database stores it."""
    # a plain SHA-256 is enough: a token is long and random, not a password
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _stored(token):
    """Return the condition matching the stored row of a token."""
    return Token.value == hash_token(token)


def is_valid_token(token):
    """Is the token stored and not expired? Raise a 403 for a blocked user."""
    # one query for the token and its user: it runs on every request with a token
    now = datetime.datetime.now(datetime.UTC)
    row = (
        DBSession.query(User.blocked)
        .join(Token, Token.userid == User.id)
        .filter(_stored(token), Token.expire > now)
        .first()
    )
    if row is None:
        return False
    if row.blocked:
        raise HTTPForbidden('account blocked')
    return True


def token_expire(token):
    """Return when a valid token expires."""
    now = datetime.datetime.now(datetime.UTC)
    return (
        DBSession.query(Token.expire)
        .filter(_stored(token), Token.expire > now)
        .scalar()
    )


def add_token(value, expire, userid):
    """Store the hash of a new token and return the token."""
    # every token is unique (its `jti` claim), so it is never stored yet
    DBSession.add(Token(value=hash_token(value), expire=expire, userid=userid))
    DBSession.flush()
    return IssuedToken(value, expire)


def remove_token(token):
    now = datetime.datetime.now(datetime.UTC)
    condition = and_(_stored(token), Token.expire > now)
    result = DBSession.execute(Token.__table__.delete().where(condition))
    if result.rowcount == 0:
        log.debug('Failed to remove a token')
    DBSession.flush()


def lock_user(userid):
    """Lock the row of the user until the end of the transaction."""
    # The changes of credentials (revoke_tokens) and the requests that issue a
    # token (login, renewal) take it first, so they run one after the other:
    # under READ COMMITTED, a revocation would not see a token a concurrent
    # renewal or login inserts, and that token would outlive the change.
    DBSession.execute(select(User.id).where(User.id == userid).with_for_update())


def revoke_tokens(userid, keep=None):
    """Delete the tokens of the user, but the one to keep."""
    # after a change of the password or the email: the sessions opened before,
    # maybe by whoever knew the old one, end
    lock_user(userid)
    condition = Token.userid == userid
    if keep is not None:
        condition = and_(condition, not_(_stored(keep)))
    DBSession.execute(Token.__table__.delete().where(condition))
    DBSession.flush()


# the claims every token issued has: a token without one is refused
REQUIRED_CLAIMS = ['exp', 'iat', 'sub', 'jti']
# the shortest key for HS256 (RFC 7518, 3.2), and for the other secrets
MINIMUM_KEY_BYTES = 32
# the settings checked: the key of the tokens, the one the API shares with the
# forum (SSO), and the one it shares with the image service. Only their names
# are logged, never their values
CHECKED_SETTINGS = (
    'jwt.private_key',
    'discourse.sso_secret',
    'image_backend.secret_key',
)


def check_secrets(settings):
    """Log an error for each secret that is too short or still a placeholder."""
    # an error, not a refusal to start: a short key in production keeps working.
    # The placeholders of config/env.default start with CHANGE_ME; the forum
    # secret is not used without a forum
    for setting in CHECKED_SETTINGS:
        if setting == 'discourse.sso_secret' and not discourse_enabled(settings):
            continue
        problem = _weakness(settings.get(setting) or '')
        if problem:
            log.error('%s %s', setting, problem)


def _weakness(value):
    # what is wrong with the value of a setting, without the value
    if value.startswith('CHANGE_ME'):
        return 'is a placeholder: use a random key'
    if len(value.encode()) < MINIMUM_KEY_BYTES:
        return f'is shorter than {MINIMUM_KEY_BYTES} bytes: use a longer random key'
    return None


def create_claims(user, now, exp, auth_time=None, app=False):
    """Return the claims of a new token of the user, issued now."""
    # jti: a random id, so that two tokens issued in the same second differ.
    # auth_time: the login the session started with, kept by the renewals;
    # app: the session of the installed app, set at the login only
    claims = {
        'sub': str(user.id),
        'username': user.username,
        'iat': int(now.timestamp()),
        'exp': int(exp.timestamp()),
        'jti': secrets.token_urlsafe(16),
        'auth_time': int((auth_time or now).timestamp()),
    }
    if app:
        claims['app'] = True
    return claims


def try_login(user, password, request, remember=True, app=False):
    # the password is read again once the lock is held: a change that ran
    # meanwhile is seen, the former password no longer opens a session
    lock_user(user.id)
    DBSession.refresh(user)
    # the password is checked first: an account not validated yet takes the
    # time of a check too (ASVS V2.2.2)
    if user.validate_password(password) and user.email_validated:
        return log_validated_user_i_know_what_i_do(user, request, remember, app)
    else:
        return None


def log_validated_user_i_know_what_i_do(user, request, remember=True, app=False):
    """Thi method may only be called for validated users.

    See the try_login function for a safe version.
    """
    # an explicit check, not an assert: `python -O` would drop it
    if not user.email_validated:
        raise ValueError('the email of the user is not validated')

    if user.blocked:
        raise HTTPForbidden('account blocked')

    lifetime = REMEMBERED_LIFETIME if remember else SESSION_LIFETIME
    now = datetime.datetime.now(datetime.UTC)
    return _new_token(user, request, now, now + lifetime, app=app)


def _new_token(user, request, now, exp, auth_time=None, app=False):
    """Issue and store a new token of the user, valid until exp."""
    token = _encode(create_claims(user, now, exp, auth_time, app), request)
    return add_token(token, exp, user.id)


def _encode(claims, request):
    """Sign the claims of a token with the key of the settings."""
    return pyjwt.encode(
        claims, key=request.registry.settings['jwt.private_key'], algorithm='HS256'
    )


def renew_token(user, request):
    """Replace the token of the request with a new one, or return None."""
    # Raise a 403 when the session cannot go on: its token was renewed already,
    # or the session reached its maximum age (the user signs in again).
    old_token = request.authorization.token
    # checked once the lock is held: a revocation that ran meanwhile is seen
    lock_user(user.id)
    if not is_valid_token(old_token):
        return None

    now = datetime.datetime.now(datetime.UTC)
    expire = token_expire(old_token)
    if expire is None:
        # expired since the check above
        return None
    if expire <= now + RENEWAL_GRACE:
        # renewed already: its grace is for the requests sent with it, a
        # second renewal would split the session in two
        raise HTTPForbidden('token already renewed')

    claims = _claims(old_token, request)
    app = claims.get('app') is True
    auth_time = _auth_time(claims)
    end = auth_time + (MAX_APP_SESSION_AGE if app else MAX_SESSION_AGE)
    if end <= expire:
        # the token already lasts until the end of the session
        raise HTTPForbidden('session too old')
    # never beyond the end of the session: the last renewals give shorter tokens
    exp = min(now + _lifetime(claims), end)

    if not _expire_soon(old_token, now, expire):
        # renewed meanwhile by a concurrent request
        raise HTTPForbidden('token already renewed')
    return _new_token(user, request, now, exp, auth_time, app)


def _expire_soon(token, now, expire):
    """Revoke a renewed token at the end of the grace period, or return False."""
    # Not at once: the requests sent with it before the client stored the new
    # one (the page loading, the other tabs) would be refused. It expires in a
    # minute, or at its own expiry if sooner. Only if its expiry is still the
    # one read (`expire`): a concurrent renewal, whichever started first,
    # changed it, so this one finds no row and is refused.
    grace_end = now + RENEWAL_GRACE
    result = DBSession.execute(
        Token.__table__.update()
        .where(and_(_stored(token), Token.expire == expire))
        .values(expire=func.least(Token.expire, grace_end))
    )
    DBSession.flush()
    return result.rowcount == 1


def _claims(token, request):
    """Return the claims of a valid token."""
    # the token was checked (signature, database); `exp` is not checked again
    # here, the row of the database says it is not expired
    return pyjwt.decode(
        token,
        key=request.registry.settings['jwt.private_key'],
        algorithms=['HS256'],
        options={
            'verify_exp': False,
            'verify_iat': False,
            'require': REQUIRED_CLAIMS,
        },
    )


def _auth_time(claims):
    """Return when the session of a token started: its login."""
    # the tokens issued before auth_time count from their issue
    started = claims.get('auth_time', claims['iat'])
    return datetime.datetime.fromtimestamp(started, datetime.UTC)


def _lifetime(claims):
    """Return the lifetime of a token: remembered or not."""
    # a token cut short by the maximum age may look like a session of a day:
    # its renewal is refused anyway, it cannot go further
    issued_for = datetime.timedelta(seconds=claims['exp'] - claims['iat'])
    # one of the two lifetimes, never another one
    return SESSION_LIFETIME if issued_for <= SESSION_LIFETIME else REMEMBERED_LIFETIME
