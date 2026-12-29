import datetime
import hashlib
import logging
import math
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Bucket:
    """A rate limit: what it counts by, and the settings of its limit and window."""

    # `key`: what a counter counts by: `user` (the account of the token),
    # `ip` (the address of the client), `account` (the account a login
    # tries, or the name tried) or `email` (the address a reset is asked for)
    key: str
    # the setting of the limit, or the settings by role of the user (`user`,
    # `moderator`, `robot`), with the default of the code
    limit: str | dict
    default_limit: int | None
    # the settings of the window (seconds), the first one set wins
    window: tuple
    default_window: int | None
    # what it counts, for the OpenAPI document
    description: str = ''

    def limit_value(self, settings, role='user'):
        """Return the limit of the deployment (of a role, for the write quota)."""
        setting = self.limit[role] if isinstance(self.limit, dict) else self.limit
        value = settings.get(setting) or self.default_limit
        return None if value is None else int(value)

    def window_value(self, settings):
        """Return the window (seconds) of the deployment."""
        value = next(
            (settings.get(s) for s in self.window if settings.get(s)),
            self.default_window,
        )
        return None if value is None else int(value)

    def settings(self):
        """Return the names of the settings of the bucket."""
        limits = self.limit.values() if isinstance(self.limit, dict) else [self.limit]
        return [*limits, *self.window]

    def describe(self, settings):
        """Describe the bucket with the values of the deployment (OpenAPI)."""
        if isinstance(self.limit, dict):
            limit = {role: self.limit_value(settings, role) for role in self.limit}
        else:
            limit = self.limit_value(settings)
        return {
            'description': self.description,
            'key': self.key,
            'limit': limit,
            'window': self.window_value(settings),
            'settings': self.settings(),
        }


_ANONYMOUS_WINDOW = ('rate_limiting.anonymous_window_span', 'rate_limiting.window_span')
# The rate limits of the API, by bucket: the limiters below read their values
# here, and the OpenAPI document describes them from here (`x-rate-limit`,
# web.openapi), with the values of the deployment.
BUCKETS = {
    # the writes of an account (POST, PUT, DELETE with a token), see
    # rate_limit_error; also counted on public writes sent with a token
    'write': Bucket(
        'user',
        {
            'user': 'rate_limiting.limit',
            'moderator': 'rate_limiting.limit_moderator',
            'robot': 'rate_limiting.limit_robot',
        },
        None,
        ('rate_limiting.window_span',),
        None,
        'The writes of the account of the token, all routes together (also '
        'the public ones, sent with a token), by role. An account over it in '
        'too many windows is blocked.',
    ),
    # the writes of the favourites (FAVOURITES_PATHS), instead of the above
    'favourites': Bucket(
        'user',
        'rate_limiting.favourites_limit',
        300,
        ('rate_limiting.favourites_window_span',),
        900,
        'The writes of the favourites of the account, instead of the above.',
    ),
    # the suggestions of links of the editor (MATCH_PATH), instead of the write
    # quota: a call after each pause in typing, which writes nothing
    'link_suggestions_match': Bucket(
        'user',
        'rate_limiting.link_suggestions_match_limit',
        200,
        ('rate_limiting.link_suggestions_match_window_span',),
        900,
        'The suggestions of internal links asked by the editor for the account, '
        'instead of the write quota.',
    ),
    # ANONYMOUS_RATE_LIMITED_BUCKETS
    'login': Bucket(
        'ip',
        'rate_limiting.anonymous_limit',
        20,
        _ANONYMOUS_WINDOW,
        900,
        'The logins of the client address, with or without a token.',
    ),
    'account_recovery': Bucket(
        'ip',
        'rate_limiting.anonymous_limit',
        20,
        _ANONYMOUS_WINDOW,
        900,
        'The password reset requests of the client address, with or without a token.',
    ),
    # the failed logins of an account, from any address (reserve_login_attempt)
    'login_failures': Bucket(
        'account',
        'rate_limiting.login_failures_limit',
        10,
        ('rate_limiting.login_failures_window_span',),
        900,
        'The failed logins of an account (or of a name), from any address: '
        'over it, its logins are refused until the window ends.',
    ),
    # the password reset emails of an address (account_recovery_limited)
    'account_recovery_email': Bucket(
        'email',
        'rate_limiting.account_recovery_limit',
        5,
        ('rate_limiting.account_recovery_window_span',),
        3600,
        'The password reset emails of an email address.',
    ),
    # NAVITIA_RATE_LIMITS
    'navitia': Bucket(
        'ip',
        'rate_limiting.navitia_limit',
        60,
        ('rate_limiting.navitia_window_span',),
        900,
        'The public transport searches (journeys, isochrones) of the client address.',
    ),
    'navitia_job': Bucket(
        'ip',
        'rate_limiting.navitia_job_limit',
        10,
        ('rate_limiting.navitia_window_span',),
        900,
        'The public transport search jobs started by the client address.',
    ),
    # client_rate_limited: only the timetables asked to Navitia, not those kept
    # by the API. A tenth of the daily budget of the timetables
    # (web.transport.DEFAULT_REQUESTS_PER_DAY): one client cannot use it all
    'timetable': Bucket(
        'ip',
        'rate_limiting.timetable_limit',
        100,
        ('rate_limiting.timetable_window_span',),
        86400,
        'The public transport timetables asked to Navitia for the client address '
        '(those already known by the API do not count).',
    ),
    # pwned_range_limited
    'pwned_range': Bucket(
        'ip',
        'rate_limiting.pwned_range_limit',
        20,
        ('rate_limiting.pwned_range_window_span',),
        600,
        'The breached password ranges asked by the client address.',
    ),
}


def rate_limited(*buckets):
    """Mark a view (or an endpoint) with the buckets it counts its requests in."""
    # read by the OpenAPI document (web.openapi: a 429 and `x-rate-limit`);
    # the test of the document checks that the functions calling a limiter
    # of this module carry it
    unknown = set(buckets) - set(BUCKETS)
    if unknown:
        raise ValueError(f'unknown rate limit buckets: {sorted(unknown)}')

    def mark(function):
        function.rate_limits = (*getattr(function, 'rate_limits', ()), *buckets)
        return function

    return mark


def write_rate_limits(path, handler):
    """Return the buckets a write route counts its requests in."""
    # as rate_limit_error decides, plus those of its view (`rate_limited`)
    buckets = []
    if path in ANONYMOUS_RATE_LIMITED_BUCKETS:
        buckets.append(ANONYMOUS_RATE_LIMITED_BUCKETS[path])
    buckets.extend(getattr(handler, 'rate_limits', ()))
    buckets.append(_user_bucket(path) or 'write')
    return tuple(buckets)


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


def _ttl(redis_client, key, window_span):
    """Return the seconds until the counter at `key` expires (its window ends)."""
    # the window by default: the counter is gone, or Redis cannot tell
    try:
        ttl = redis_client.ttl(key)
    except Exception:
        log.exception('Redis error while reading the rate limit window of %s', key)
        return window_span
    return max(1, ttl) if ttl and ttl > 0 else window_span


def _retry_after(redis_client, key, window_span, limit):
    """Count the request; return the seconds to wait if over the limit, else 0."""
    if not _is_anonymous_request_rate_limited(redis_client, key, window_span, limit):
        return 0
    if redis_client is None:
        return window_span
    return _ttl(redis_client, key, window_span)


def too_many_requests(retry_after, message='Rate limit reached'):
    """Return the 429 of a request over a limit, with `Retry-After` (seconds)."""
    return HTTPTooManyRequests(
        message, headers={'Retry-After': str(max(1, int(retry_after)))}
    )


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
    bucket = BUCKETS['login_failures']
    limit = bucket.limit_value(settings)
    window_span = bucket.window_value(settings)
    redis_client = _get_anonymous_rate_limit_redis_client()
    if redis_client is None:
        return True
    key = _login_failures_key(settings, account)
    try:
        return redis_client.eval(_RESERVE_SCRIPT, 1, key, window_span, limit) == 1
    except Exception:
        log.exception('Redis error while reserving a login attempt for %s', key)
        return True


def login_retry_after(settings, account):
    """Return the seconds until the failed logins of the account are forgotten."""
    window_span = BUCKETS['login_failures'].window_value(settings)
    redis_client = _get_anonymous_rate_limit_redis_client()
    if redis_client is None:
        return window_span
    return _ttl(redis_client, _login_failures_key(settings, account), window_span)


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
    """Count a password reset request for an address: the seconds to wait, or 0."""
    # against mailbombing one address, whatever the client addresses. Counted
    # whether an account uses the address or not: the 429 tells nothing
    # (ASVS V2.5.7); the key holds a hash, not the address
    address = hashlib.sha256(address.strip().lower().encode()).hexdigest()
    window_span = BUCKETS['account_recovery_email'].window_value(settings)
    limit = BUCKETS['account_recovery_email'].limit_value(settings)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'account_recovery', address)
    limited = _retry_after(redis_client, key, window_span, limit)
    if limited:
        log.warning('ACCOUNT RECOVERY RATE LIMIT REACHED for %s', address[:12])
    return limited


def _check_anonymous_rate_limit(request, settings, bucket):
    """
    Return the seconds to wait if the anonymous `request` is rate limited, else 0.

    The request is identified by its client IP, and is considered rate
    limited if it has exceeded the allowed number of attempts for the
    given `bucket` (e.g. "login") during the current time window.
    """
    window_span = BUCKETS[bucket].window_value(settings)
    limit = BUCKETS[bucket].limit_value(settings)

    # Namespace the key with the same prefix used for the cache, so that
    # dev/test/prod instances sharing a Redis server don't collide.
    key = _key(settings, 'anon', bucket, _client_ip(request))

    redis_client = _get_anonymous_rate_limit_redis_client()
    limited = _retry_after(redis_client, key, window_span, limit)

    if limited:
        log.warning(
            'ANONYMOUS RATE LIMIT REACHED for bucket "%s" from %s',
            bucket,
            _client_ip(request),
        )

    return limited


# The Navitia routes are public reads, each one paid per call to Navitia: a
# client is limited by its address, whatever its account, in a window of
# rate_limiting.navitia_window_span seconds (BUCKETS).
NAVITIA_RATE_LIMITS = (
    # journeys and isochrones: one call to Navitia each
    'navitia',
    # the jobs of the journey searches: up to hundreds of calls each
    'navitia_job',
)


def navitia_rate_limited(request, settings, bucket):
    """Count a Navitia request of the client: the seconds to wait, or 0."""
    limit = BUCKETS[bucket].limit_value(settings)
    window_span = BUCKETS[bucket].window_value(settings)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'navitia', bucket, _client_ip(request))
    limited = _retry_after(redis_client, key, window_span, limit)
    if limited:
        log.warning(
            'NAVITIA RATE LIMIT REACHED for bucket "%s" from %s',
            bucket,
            _client_ip(request),
        )
    return limited


def client_rate_limited(settings, bucket, client):
    """Count a request of a client address in a bucket: the seconds to wait, or 0."""
    limit = BUCKETS[bucket].limit_value(settings)
    window_span = BUCKETS[bucket].window_value(settings)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, 'anon', bucket, client or 'unknown')
    limited = _retry_after(redis_client, key, window_span, limit)
    if limited:
        log.warning('%s RATE LIMIT REACHED from %s', bucket.upper(), client)
    return limited


def pwned_range_limited(settings, client):
    """Count a breached passwords range request: the seconds to wait, or 0."""
    # the UI asks one when a password typed changes: a few per form
    return client_rate_limited(settings, 'pwned_range', client)


# The writes of the favourites of a user (and their former /tags/ routes):
# personal lists, not changes of the guidebook. Sorting a long list into
# folders takes one request per document, which went over the write quota of
# the user (and counted towards being blocked). They have their own counter in
# Redis, per user, which never blocks the account nor alerts the moderators.
FAVOURITES_PATHS = ('/favourites/', '/tags/add', '/tags/remove')


MATCH_PATH = '/documents/link-suggestions/match'


def _user_bucket(path):
    """Return the bucket of a write route counted apart from the write quota."""
    if path.startswith(FAVOURITES_PATHS):
        return 'favourites'
    if path == MATCH_PATH:
        return 'link_suggestions_match'
    return None


def user_rate_limited(settings, bucket, user_id):
    """Count a request of the user in a bucket of its own: the seconds to wait, or 0."""
    limit = BUCKETS[bucket].limit_value(settings)
    window_span = BUCKETS[bucket].window_value(settings)
    redis_client = _get_anonymous_rate_limit_redis_client()
    key = _key(settings, bucket, user_id)
    limited = _retry_after(redis_client, key, window_span, limit)
    if limited:
        log.warning('%s RATE LIMIT REACHED FOR USER %s', bucket.upper(), user_id)
    return limited


def favourites_rate_limited(settings, user_id):
    """Count a write of the favourites of the user: the seconds to wait, or 0."""
    return user_rate_limited(settings, 'favourites', user_id)


def rate_limit_error(request, settings):
    """Return the error answering a write request over its rate limit, or None."""
    # web.handlers calls it in the transaction of the request: the counters it
    # updates are committed with the request, also when it answers an error.
    # Only write requests are considered for rate limiting.
    if request.method not in ['POST', 'PUT', 'DELETE']:
        return None

    bucket = ANONYMOUS_RATE_LIMITED_BUCKETS.get(request.path)
    if bucket is not None:
        retry_after = _check_anonymous_rate_limit(request, settings, bucket)
        if retry_after:
            return too_many_requests(retry_after)

    if request.authorization is None or request.authenticated_userid is None:
        # anonymous, or a token whose claims are refused: the permission of
        # the route answers
        return None

    own_bucket = _user_bucket(request.path)
    if own_bucket is not None:
        retry_after = user_rate_limited(
            settings, own_bucket, request.authenticated_userid
        )
        if retry_after:
            return too_many_requests(retry_after)
        return None

    user = DBSession.get(User, request.authenticated_userid)
    if user is None:
        return HTTPBadRequest('Unknown user')

    now = datetime.datetime.now(datetime.UTC)
    if user.ratelimit_reset is None or user.ratelimit_reset < now:
        # No window exists or it is expired: create a new one.
        bucket = BUCKETS['write']
        span = bucket.window_value(settings)
        limit = bucket.limit_value(
            settings,
            'robot' if user.robot else 'moderator' if user.moderator else 'user',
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

        # the window of the account ends at ratelimit_reset
        return too_many_requests(
            math.ceil((user.ratelimit_reset - now).total_seconds())
        )

    return None
