from unittest.mock import Mock, patch

import requests

from c2corg_api.tests.contract import check_snapshot, contract

RANGE = ('GET', '/users/pwned_range/{prefix}')
HIBP = 'c2corg_api.web.pwned_passwords.requests.get'


class TestPwnedRange:
    @contract(RANGE)
    def test_range(self, browser):
        text = '0018A45C4D1DEF81644B54AB7F969B88D65:1\r\n'
        with patch(HIBP, return_value=Mock(text=text, status_code=200)):
            response = browser.get('/users/pwned_range/21BD1')
        check_snapshot('users_pwned_range', response, extra_headers=['Cache-Control'])
        assert response.text == text

    @contract(RANGE)
    def test_unavailable(self, browser):
        with patch(HIBP, side_effect=requests.Timeout('slow')):
            response = browser.get('/users/pwned_range/21BD1', status=503)
        check_snapshot('users_pwned_range_unavailable', response)
