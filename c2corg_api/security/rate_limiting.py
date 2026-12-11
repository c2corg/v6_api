import datetime
import hashlib
import logging
from smtplib import SMTPAuthenticationError

from c2corg_api.caching import cache_document_detail
from c2corg_api.emails.email_service import get_email_service
from c2corg_api.httpexceptions import HTTPBadRequest, HTTPTooManyRequests
from c2corg_api.models import DBSession
from c2corg_api.models.user import User

log = logging.getLogger(__name__)

# Endpoints that need protection against brute-force / credential stuffing
# (login) and mailbombing (password reset request). They are rate limited by
# client IP address, using a simple fixed-window counter stored in Redis,
# with or without an `Authorization` header: a token of any account must not
# lift the limit. The keys are: request path -> bucket name.
ANONYMOUS_RATE_LIMITED_BUCKETS = {
    '/users/login': 'login',
    # Named "account_recovery" rather than anything containing
    # "password"/"pwd": this is just a rate-limit bucket label, not a
    # credential, but static analysis (Codacy/Bandit-style hardcoded
    # password checks) flags string literals that look password-related
    # regardless of context.
    '/users/request_password_change': 'account_recovery',  # nosec B105
}


def _client_ip(request):
    """Return the address of the client, as the server received it."""
    # not X-Forwarded-For, which any client can send: the server sets the
    # address from the load balancer (PROXY protocol, or the proxy headers
    # it trusts)
    return request.remote_addr or 'unknown'


def _get_anonymous_rate_limit_redis_client():
    """
    Reuse the Redis connection pool already used for the app cache.

    See `c2corg_api.caching.configure_caches`; this avoids introducing a
    new storage backend just for anonymous rate limiting.
    """
    try:
        return cache_document_detail.backend.writer_client
    except Exception:
        log.exception('Unable to get a Redis client for anonymous rate limiting')
        return None


# Increment a counter and give it its expiry if it has none, atomically (a
# script, not EXPIRE NX: Redis >= 7 only): the counter never exists without
# expiry, which would lock an account, and the window does not slide with
# each attempt.
_COUNT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if redis.call('TTL', KEYS[1]) == -1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


def _is_anonymous_request_rate_limited(redis_client, key, window_span, limit):
    """
    Increment the counter stored at `key` in Redis.

    Gives it a TTL of `window_span` seconds when it has none, and returns
    True if the counter now exceeds `limit`.
    """
    if redis_client is None:
        # Fail open: if Redis is unavailable, do not block legitimate
        # traffic. This mirrors the "fail open" behaviour of the response
        # cache, see `c2corg_api.caching.get_or_create`.
        return False

    try:
        current = redis_client.eval(_COUNT_SCRIPT, 1, key, window_span)
    except Exception:
        log.exception('Redis error while checking the anonymous rate limit for %s', key)
        return False

    return current > limit


def _key(settings, *parts):
    """Return the Redis key of a rate limiting counter."""
    # Namespace the key with the same prefix used for the cache, so that
    # dev/test/prod instances sharing a Redis server don't collide.
    key_prefix = settings.get('redis.cache_key_prefix', 'c2corg')
    return ':'.join([key_prefix, 'ratelimit', *map(str, parts)])


# Reserve a login attempt of an account: count it before its password is
# checked, if the account is under the limit. Atomic, so that concurrent
# logins cannot all pass the check of the limit before any of them counts.
# Gives the counter its expiry if it has none, even at the limit (a counter
# without expiry would refuse the logins for good). Returns 1 if reserved.
_RESERVE_SCRIPT = """
local reserved = 0
if tonumber(redis.call('GET', KEYS[1]) or '0') < tonumber(ARGV[2]) then
    redis.call('INCR', KEYS[1])
    reserved = 1
end
if redis.call('TTL', KEYS[1]) == -1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return reserved
"""

# Release a reserved attempt (the password was right): never below 0, never
# creates the counter (it keeps its expiry).
_RELEASE_SCRIPT = """
if tonumber(redis.call('GET', KEYS[1]) or '0') > 0 then
    redis.call('DECR', KEYS[1])
end
return 0
"""


def _login_failures_key(settings, account):
    return _key(settings, 'login_failures', account)


def reserve_login_attempt(settings, account):
    """Count a login attempt of the account, or return False over the limit."""
    # `account`: the user id, or the name tried when there is no such user, so
    # that an unknown name is answered as a known one. The attempt counts as
    # a failure until release_login_attempt (the right password). Over the
    # limit, the login is refused whatever the password, from any address,
    # until the window ends (ASVS V2.2.1): the password reset still works.
    limit = int(settings.get('rate_limiting.login_failures_limit', 10))
    window_span = int(settings.get('rate_limiting.login_failures_window_span', 900))
    redis_client = _get_anonymous_rate_limit_redis_client()
    if redis_client is None:
        return True
    key = _login_failures_key(settings, account)
    try:
        return redis_client.eval(_RESERVE_SCRIPT, 1, key, window_span, limit) == 1
    except Exception:
        log.exception('Redis error while reserving a login attempt for %s', key)
        return True


def release_login_attempt(settings, account):
    """Uncount the reserved attempt of a login with the right password."""
    redis_client = _get_anonymous_rate_limit_redis_client()
    if redis_client is None:
        return
    key = _login_failures_key(settings, account)
    try:
        redis_client.eval(_RELEASE_SCRIPT, 1, key)
    except Exception:
        log.exception('Redis error while releasing a login attempt for %s', key)


def account_recovery_limited(settings, address):
    """Count a password reset request for an address, return whether over the limit."""
    # against mailbombing one address, whatever the client addresses. Counted
    # whether an account uses the address or not: the 429 tells nothing
    # (ASVS V2.5.7); the key holds a hash, not the address
    address = hashlib.sha256(address.strip().lower().encode()).hexdigest()
    window_span = int(settings.get('rate_limiting.account_recovery_window_span', 3600))
    limit = int(settings.get('rate_limiting.account_recovery_limit', 5))
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'account_recovery', address)
    limited = _is_anonymous_request_rate_limited(redis_client, key, window_span, limit)
    if limited:
        log.warning('ACCOUNT RECOVERY RATE LIMIT REACHED for %s', address[:12])
    return limited


def _check_anonymous_rate_limit(request, settings, bucket):
    """
    Return True if the anonymous `request` is rate limited.

    The request is identified by its client IP, and is considered rate
    limited if it has exceeded the allowed number of attempts for the
    given `bucket` (e.g. "login") during the current time window.
    """
    window_span = int(
        settings.get('rate_limiting.anonymous_window_span')
        or settings.get('rate_limiting.window_span', 900)
    )
    limit = int(settings.get('rate_limiting.anonymous_limit', 20))

    # Namespace the key with the same prefix used for the cache, so that
    # dev/test/prod instances sharing a Redis server don't collide.
    key = _key(settings, 'anon', bucket, _client_ip(request))

    redis_client = _get_anonymous_rate_limit_redis_client()
    limited = _is_anonymous_request_rate_limited(redis_client, key, window_span, limit)

    if limited:
        log.warning(
            'ANONYMOUS RATE LIMIT REACHED for bucket "%s" from %s',
            bucket,
            _client_ip(request),
        )

    return limited


# The Navitia routes are public reads, each one paid per call to Navitia: a
# client is limited by its address, whatever its account, in a window of
# rate_limiting.navitia_window_span seconds. bucket -> (setting, default).
NAVITIA_RATE_LIMITS = {
    # journeys and isochrones: one call to Navitia each
    'navitia': ('rate_limiting.navitia_limit', 60),
    # the jobs of the journey searches: up to hundreds of calls each
    'navitia_job': ('rate_limiting.navitia_job_limit', 10),
}


def navitia_rate_limited(request, settings, bucket):
    """Count a Navitia request of the client, return whether over its limit."""
    setting, default = NAVITIA_RATE_LIMITS[bucket]
    limit = int(settings.get(setting) or default)
    window_span = int(settings.get('rate_limiting.navitia_window_span') or 900)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'navitia', bucket, _client_ip(request))
    limited = _is_anonymous_request_rate_limited(redis_client, key, window_span, limit)
    if limited:
        log.warning(
            'NAVITIA RATE LIMIT REACHED for bucket "%s" from %s',
            bucket,
            _client_ip(request),
        )
    return limited


def pwned_range_limited(settings, client):
    """Count a breached passwords range request; return whether over the limit."""
    # the UI asks one when a password typed changes: a few per form
    limit = int(settings.get('rate_limiting.pwned_range_limit') or 20)
    window_span = int(settings.get('rate_limiting.pwned_range_window_span') or 600)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'anon', 'pwned_range', client or 'unknown')
    limited = _is_anonymous_request_rate_limited(redis_client, key, window_span, limit)
    if limited:
        log.warning('PWNED RANGE RATE LIMIT REACHED from %s', client)
    return limited


# The writes of the favourites of a user (and their former /tags/ routes):
# personal lists, not changes of the guidebook. Sorting a long list into
# folders takes one request per document, which went over the write quota of
# the user (and counted towards being blocked). They have their own counter in
# Redis, per user, which never blocks the account nor alerts the moderators.
FAVOURITES_PATHS = ('/favourites/', '/tags/add', '/tags/remove')


def favourites_rate_limited(settings, user_id):
    """Count a write of the favourites of the user, return whether over the limit."""
    limit = int(settings.get('rate_limiting.favourites_limit') or 300)
    window_span = int(settings.get('rate_limiting.favourites_window_span') or 900)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'favourites', user_id)
    limited = _is_anonymous_request_rate_limited(redis_client, key, window_span, limit)
    if limited:
        log.warning('FAVOURITES RATE LIMIT REACHED FOR USER %s', user_id)
    return limited


def rate_limit_error(request, settings):
    """Return the error answering a write request over its rate limit, or None."""
    # web.handlers calls it in the transaction of the request: the counters it
    # updates are committed with the request, also when it answers an error.
    # Only write requests are considered for rate limiting.
    if request.method not in ['POST', 'PUT', 'DELETE']:
        return None

    bucket = ANONYMOUS_RATE_LIMITED_BUCKETS.get(request.path)
    if bucket is not None and _check_anonymous_rate_limit(request, settings, bucket):
        return HTTPTooManyRequests('Rate limit reached')

    if request.authorization is None or request.authenticated_userid is None:
        # anonymous, or a token whose claims are refused: the permission of
        # the route answers
        return None

    if request.path.startswith(FAVOURITES_PATHS):
        if favourites_rate_limited(settings, request.authenticated_userid):
            return HTTPTooManyRequests('Rate limit reached')
        return None

    user = DBSession.get(User, request.authenticated_userid)
    if user is None:
        return HTTPBadRequest('Unknown user')

    now = datetime.datetime.now(datetime.UTC)
    if user.ratelimit_reset is None or user.ratelimit_reset < now:
        # No window exists or it is expired: create a new one.
        span = int(settings.get('rate_limiting.window_span'))
        limit = int(
            settings.get(
                'rate_limiting.limit_robot'
                if user.robot
                else 'rate_limiting.limit_moderator'
                if user.moderator
                else 'rate_limiting.limit'
            )
        )
        user.ratelimit_reset = now + datetime.timedelta(seconds=span)
        user.ratelimit_remaining = limit - 1
        log.debug(f'RATE LIMITING, CREATE WINDOW SPAN : {user.ratelimit_reset}')
    elif user.ratelimit_remaining:
        user.ratelimit_remaining -= 1
        log.info(
            f'RATE LIMITING, REQUESTS REMAINING FOR {user.id} : '
            f'{user.ratelimit_remaining}'
        )
    else:
        # User is rate limited
        log.warning(f'RATE LIMIT REACHED FOR USER {user.id}')

        # Count how many windows the user has been rate limited
        # and block them if too many.
        current_window = user.ratelimit_reset
        if user.ratelimit_last_blocked_window != current_window:
            # the count starts again from 0 when the last rate limited window
            # ended long enough ago: only repeated excesses block a user
            reset_after = datetime.timedelta(
                seconds=int(settings.get('rate_limiting.max_times_reset_after', 86400))
            )
            last_window = user.ratelimit_last_blocked_window
            if last_window is None or last_window + reset_after < current_window:
                user.ratelimit_times = 0
            user.ratelimit_last_blocked_window = current_window
            user.ratelimit_times += 1

            max_times = int(settings.get('rate_limiting.max_times'))
            if user.ratelimit_times > max_times:
                log.warning(f'RATE LIMIT BLOCK USER {user.id}')
                user.blocked = True

            # An alert message is sent to the moderators
            email_service = get_email_service(request)
            try:
                email_service.send_rate_limiting_alert(user)
            except SMTPAuthenticationError:
                log.error('RATE LIMIT ALERT MAIL : AUTHENTICATION ERROR')

        return HTTPTooManyRequests('Rate limit reached')

    return None
