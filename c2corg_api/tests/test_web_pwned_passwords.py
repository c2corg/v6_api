from unittest.mock import Mock, patch

import pytest
import requests

from c2corg_api.security.rate_limiting import (
    _get_anonymous_rate_limit_redis_client,
    _key,
)

URL = '/users/pwned_range/{}'
HIBP = 'c2corg_api.web.pwned_passwords.requests.get'
RANGE = '0018A45C4D1DEF81644B54AB7F969B88D65:1\r\n00D4F6E8FA6EECAD2A3AA415EEC418D38EC:0'


@pytest.fixture
def no_counter(settings, monkeypatch):
    """A low limit, with no counter left from another test."""
    monkeypatch.setitem(settings, 'rate_limiting.pwned_range_limit', '2')
    redis_client = _get_anonymous_rate_limit_redis_client()

    def clear():
        for key in redis_client.scan_iter(_key(settings, 'anon', 'pwned_range', '*')):
            redis_client.delete(key)

    clear()
    yield
    clear()


def test_the_range_of_hibp(client, no_counter):
    with patch(HIBP, return_value=Mock(text=RANGE, status_code=200)) as get:
        response = client.get(URL.format('21BD1'), status=200)
    assert response.text == RANGE
    assert response.headers['Content-Type'].startswith('text/plain')
    assert response.headers['Cache-Control'] == 'private, max-age=86400'
    # the prefix only, padded
    [url], kwargs = get.call_args
    assert url == 'https://api.pwnedpasswords.com/range/21BD1'
    assert kwargs['headers']['Add-Padding'] == 'true'


@pytest.mark.parametrize('prefix', ['21bd1', '21BD', '21BD12', 'GGGGG'])
def test_a_prefix_of_5_hex_upper_case(client, no_counter, prefix):
    with patch(HIBP) as get:
        client.get(URL.format(prefix), status=422)
    get.assert_not_called()


def test_hibp_unavailable(client, no_counter):
    with patch(HIBP, side_effect=requests.ConnectionError('down')):
        body = client.get(URL.format('21BD1'), status=503).json
    assert body['errors'][0]['description'] == 'Breached passwords unavailable'


def test_limited_per_client(client, no_counter):
    with patch(HIBP, return_value=Mock(text=RANGE, status_code=200)) as get:
        for _ in range(2):
            client.get(URL.format('21BD1'), status=200)
        response = client.get(URL.format('21BD1'), status=429)
    assert get.call_count == 2
    assert 0 < int(response.headers['Retry-After']) <= 600
