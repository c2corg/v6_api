import unittest
from unittest.mock import patch

from c2corg_api.httpexceptions import HTTPTooManyRequests
from c2corg_api.security.rate_limiting import (
    _COUNT_SCRIPT,
    _RELEASE_SCRIPT,
    _RESERVE_SCRIPT,
    ANONYMOUS_RATE_LIMITED_BUCKETS,
    _check_anonymous_rate_limit,
    _client_ip,
    _is_anonymous_request_rate_limited,
    account_recovery_limited,
    navitia_rate_limited,
    rate_limit_error,
    release_login_attempt,
    reserve_login_attempt,
)


class _Request:
    """The part of a request the rate limiting reads."""

    def __init__(self):
        self.method = 'GET'
        self.path = '/'
        self.headers = {}
        self.remote_addr = None
        self.authorization = None


class FakeRedis:
    """
    A minimal in-memory stand-in for the Redis client API.

    Only covers the subset used for anonymous rate limiting (the counting
    script, `get`, `ttl`, `expire`), so that the logic can be unit tested
    without a running Redis server.
    """

    def __init__(self):
        """Initialize empty in-memory counters and expirations."""
        self._counters = {}
        self.expirations = {}

    def eval(self, script, numkeys, key, *args):
        # what the scripts of rate_limiting do
        if script == _COUNT_SCRIPT:
            self._counters[key] = self._counters.get(key, 0) + 1
            self.expirations.setdefault(key, args[0])
            return self._counters[key]
        if script == _RESERVE_SCRIPT:
            window_span, limit = args
            reserved = self._counters.get(key, 0) < limit
            if reserved:
                self._counters[key] = self._counters.get(key, 0) + 1
            if key in self._counters:
                self.expirations.setdefault(key, window_span)
            return int(reserved)
        assert script == _RELEASE_SCRIPT
        if self._counters.get(key, 0) > 0:
            self._counters[key] -= 1
        return 0

    def pipeline(self, transaction=True):
        return FakePipeline(self)

    def get(self, key):
        return self._counters.get(key)

    def ttl(self, key):
        if key not in self._counters:
            return -2
        return self.expirations.get(key, -1)

    def expire(self, key, ttl):
        self.expirations[key] = ttl
        return True


class FakePipeline:
    """Commands queued, run by `execute`."""

    def __init__(self, redis):
        """Queue the commands for `redis`."""
        self._redis = redis
        self._commands = []

    def get(self, key):
        self._commands.append(('get', key))

    def ttl(self, key):
        self._commands.append(('ttl', key))

    def execute(self):
        return [getattr(self._redis, command)(key) for command, key in self._commands]


class FailingRedis:
    def eval(self, *args):
        raise ConnectionError('redis is down')

    def pipeline(self, transaction=True):
        return FailingPipeline()


class FailingPipeline:
    def get(self, key):
        pass

    def ttl(self, key):
        pass

    def execute(self):
        raise ConnectionError('redis is down')


class DummyRegistry:
    def __init__(self, settings):
        """Wrap `settings` in a Pyramid-registry-like object."""
        self.settings = settings


class TestClientIp:
    def test_ignores_x_forwarded_for(self):
        request = _Request()
        request.remote_addr = '198.51.100.7'
        request.headers['X-Forwarded-For'] = '203.0.113.5, 10.0.0.1'
        assert _client_ip(request) == '198.51.100.7'

    def test_uses_remote_addr(self):
        request = _Request()
        request.remote_addr = '198.51.100.7'
        assert _client_ip(request) == '198.51.100.7'

    def test_without_remote_addr(self):
        request = _Request()
        assert _client_ip(request) == 'unknown'


class TestIsAnonymousRequestRateLimited:
    def test_allows_requests_under_the_limit(self):
        redis_client = FakeRedis()
        for _ in range(3):
            limited = _is_anonymous_request_rate_limited(
                redis_client, 'k', window_span=60, limit=3
            )
        assert not limited

    def test_blocks_requests_over_the_limit(self):
        redis_client = FakeRedis()
        limited = None
        for _ in range(4):
            limited = _is_anonymous_request_rate_limited(
                redis_client, 'k', window_span=60, limit=3
            )
        assert limited

    def test_sets_expiration_only_on_first_increment(self):
        redis_client = FakeRedis()
        _is_anonymous_request_rate_limited(redis_client, 'k', window_span=42, limit=3)
        _is_anonymous_request_rate_limited(redis_client, 'k', window_span=42, limit=3)
        assert redis_client.expirations == {'k': 42}

    def test_fails_open_when_redis_client_is_none(self):
        limited = _is_anonymous_request_rate_limited(None, 'k', window_span=60, limit=1)
        assert not limited

    def test_fails_open_on_redis_error(self):
        limited = _is_anonymous_request_rate_limited(
            FailingRedis(), 'k', window_span=60, limit=1
        )
        assert not limited


class TestCheckAnonymousRateLimit:
    def _make_request(self, ip='192.0.2.1'):
        request = _Request()
        request.remote_addr = ip
        return request

    @patch('c2corg_api.security.rate_limiting._get_anonymous_rate_limit_redis_client')
    def test_blocks_after_the_configured_limit(self, get_client):
        redis_client = FakeRedis()
        get_client.return_value = redis_client
        registry = DummyRegistry(
            {
                'rate_limiting.anonymous_window_span': '60',
                'rate_limiting.anonymous_limit': '2',
            }
        )
        request = self._make_request()

        assert not _check_anonymous_rate_limit(request, registry.settings, 'login')
        assert not _check_anonymous_rate_limit(request, registry.settings, 'login')
        assert _check_anonymous_rate_limit(request, registry.settings, 'login')

    @patch('c2corg_api.security.rate_limiting._get_anonymous_rate_limit_redis_client')
    def test_different_ips_are_tracked_independently(self, get_client):
        redis_client = FakeRedis()
        get_client.return_value = redis_client
        registry = DummyRegistry(
            {
                'rate_limiting.anonymous_window_span': '60',
                'rate_limiting.anonymous_limit': '1',
            }
        )

        request_a = self._make_request('192.0.2.1')
        request_b = self._make_request('192.0.2.2')

        assert not _check_anonymous_rate_limit(request_a, registry.settings, 'login')
        # request_a is now at the limit, but request_b is a different IP
        assert not _check_anonymous_rate_limit(request_b, registry.settings, 'login')
        assert _check_anonymous_rate_limit(request_a, registry.settings, 'login')

    @patch('c2corg_api.security.rate_limiting._get_anonymous_rate_limit_redis_client')
    def test_different_buckets_are_tracked_independently(self, get_client):
        redis_client = FakeRedis()
        get_client.return_value = redis_client
        registry = DummyRegistry(
            {
                'rate_limiting.anonymous_window_span': '60',
                'rate_limiting.anonymous_limit': '1',
            }
        )
        request = self._make_request()

        assert not _check_anonymous_rate_limit(request, registry.settings, 'login')
        # a different bucket (account recovery) has its own counter
        assert not _check_anonymous_rate_limit(
            request, registry.settings, 'account_recovery'
        )


class TestRateLimitingTweenAnonymous:
    """
    Test that the rate limiting routes anonymous requests correctly.

    Requests to the configured protected paths must go through the
    anonymous rate limiter, and every other anonymous request must be
    left untouched.
    """

    def _make_request(self, method, path):
        request = _Request()
        request.method = method
        request.path = path
        request.authorization = None
        return request

    def test_known_paths_are_covered(self):
        assert ANONYMOUS_RATE_LIMITED_BUCKETS['/users/login'] == 'login'
        assert (
            ANONYMOUS_RATE_LIMITED_BUCKETS['/users/request_password_change']
            == 'account_recovery'
        )

    @patch('c2corg_api.security.rate_limiting._check_anonymous_rate_limit')
    def test_login_is_blocked_when_rate_limited(self, check):
        check.return_value = True
        request = self._make_request('POST', '/users/login')

        error = rate_limit_error(request, {})

        assert isinstance(error, HTTPTooManyRequests)
        check.assert_called_once_with(request, {}, 'login')

    @patch('c2corg_api.security.rate_limiting._check_anonymous_rate_limit')
    def test_a_token_does_not_lift_the_limit(self, check):
        # the token of any account: before, it skipped the limit by address
        check.return_value = True
        request = self._make_request('POST', '/users/login')
        request.authorization = object()

        error = rate_limit_error(request, {})

        assert isinstance(error, HTTPTooManyRequests)
        check.assert_called_once_with(request, {}, 'login')

    @patch('c2corg_api.security.rate_limiting._check_anonymous_rate_limit')
    def test_login_is_allowed_when_not_rate_limited(self, check):
        check.return_value = False
        request = self._make_request('POST', '/users/login')

        assert rate_limit_error(request, {}) is None
        check.assert_called_once()

    @patch('c2corg_api.security.rate_limiting._check_anonymous_rate_limit')
    def test_unrelated_anonymous_paths_are_not_rate_limited(self, check):
        request = self._make_request('POST', '/waypoints')

        assert rate_limit_error(request, {}) is None
        check.assert_not_called()

    @patch('c2corg_api.security.rate_limiting._check_anonymous_rate_limit')
    def test_get_requests_are_never_rate_limited(self, check):
        request = self._make_request('GET', '/users/login')

        assert rate_limit_error(request, {}) is None
        check.assert_not_called()


_CLIENT = 'c2corg_api.security.rate_limiting._get_anonymous_rate_limit_redis_client'
_SETTINGS = {
    'redis.cache_key_prefix': 'test',
    'rate_limiting.login_failures_limit': '3',
    'rate_limiting.login_failures_window_span': '900',
    'rate_limiting.account_recovery_limit': '2',
    'rate_limiting.account_recovery_window_span': '3600',
}


class TestLoginFailures:
    @patch(_CLIENT)
    def test_refused_from_the_limit(self, get_client):
        redis_client = get_client.return_value = FakeRedis()
        for _ in range(3):
            assert reserve_login_attempt(_SETTINGS, 'user:1')
        assert not reserve_login_attempt(_SETTINGS, 'user:1')
        # the window starts with the first attempt
        assert redis_client.expirations == {'test:ratelimit:login_failures:user:1': 900}

    @patch(_CLIENT)
    def test_right_password_released(self, get_client):
        get_client.return_value = FakeRedis()
        for _ in range(3):
            assert reserve_login_attempt(_SETTINGS, 'user:1')
            release_login_attempt(_SETTINGS, 'user:1')
        assert reserve_login_attempt(_SETTINGS, 'user:1')

    @patch(_CLIENT)
    def test_accounts_are_counted_apart(self, get_client):
        get_client.return_value = FakeRedis()
        for _ in range(3):
            reserve_login_attempt(_SETTINGS, 'user:1')
        assert reserve_login_attempt(_SETTINGS, 'user:2')
        assert reserve_login_attempt(_SETTINGS, 'name:someone')

    @patch(_CLIENT)
    def test_fails_open_without_redis(self, get_client):
        get_client.return_value = FailingRedis()
        for _ in range(5):
            assert reserve_login_attempt(_SETTINGS, 'user:1')
        release_login_attempt(_SETTINGS, 'user:1')


class TestAccountRecovery:
    @patch(_CLIENT)
    def test_limited_over_the_limit(self, get_client):
        get_client.return_value = FakeRedis()
        assert not account_recovery_limited(_SETTINGS, 'me@example.org')
        assert not account_recovery_limited(_SETTINGS, 'me@example.org')
        # the same address, whatever its case and spaces
        assert account_recovery_limited(_SETTINGS, ' Me@Example.org')
        assert not account_recovery_limited(_SETTINGS, 'other@example.org')

    @patch(_CLIENT)
    def test_fails_open_without_redis(self, get_client):
        get_client.return_value = FailingRedis()
        for _ in range(3):
            assert not account_recovery_limited(_SETTINGS, 'me@example.org')


if __name__ == '__main__':
    unittest.main()


def test_navitia_rate_limited_per_client_and_bucket():
    """Test that the Navitia requests are limited per address, for each bucket."""
    redis = FakeRedis()
    settings = {'rate_limiting.navitia_job_limit': '2'}
    request = _Request()
    request.remote_addr = '192.0.2.1'
    other = _Request()
    other.remote_addr = '192.0.2.2'
    with patch(
        'c2corg_api.security.rate_limiting._get_anonymous_rate_limit_redis_client',
        return_value=redis,
    ):
        limited = [
            navitia_rate_limited(request, settings, 'navitia_job') for _ in range(3)
        ]
        # the seconds until the window ends when over the limit (Retry-After)
        assert limited == [0, 0, 900]
        # another client, another bucket: their own counters
        assert not navitia_rate_limited(other, settings, 'navitia_job')
        assert not navitia_rate_limited(request, settings, 'navitia')
    # the window by default
    assert set(redis.expirations.values()) == {900}


def test_navitia_rate_limited_redis_down():
    """Test that the Navitia requests are not limited when Redis is down."""
    with patch(
        'c2corg_api.security.rate_limiting._get_anonymous_rate_limit_redis_client',
        return_value=FailingRedis(),
    ):
        assert not navitia_rate_limited(_Request(), {}, 'navitia')
