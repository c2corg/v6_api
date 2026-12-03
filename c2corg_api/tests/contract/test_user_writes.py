from unittest.mock import patch

import pytest

from c2corg_api.models.user import User
from c2corg_api.tests.contract import check_snapshot, contract

ANONYMOUS_LIMIT = 'c2corg_api.security.rate_limiting._is_anonymous_request_rate_limited'

# dummy credentials of the tests, refused or never checked
WRONG_PASSWORD = 'wrong'  # nosec B105
NEW_PASSWORD = 'a new password'  # nosec B105
WRONG_SSO_SECRET = 'wrong'  # nosec B105


@pytest.mark.usefixtures('discourse')
class TestLoginWrites:
    @contract(('POST', '/users/login'))
    def test_anonymous_rate_limit(self, browser):
        # the login is rate limited by the client address the server got,
        # not by an X-Forwarded-For the client sent
        with patch(ANONYMOUS_LIMIT, return_value=True) as limited:
            response = browser.post(
                '/users/login',
                {'username': 'contributor', 'password': WRONG_PASSWORD},
                headers={'X-Forwarded-For': '203.0.113.7, 10.0.0.1'},
                extra_environ={'REMOTE_ADDR': '198.51.100.7', 'REMOTE_PORT': '50000'},
                status=429,
            )
        check_snapshot('users_login_rate_limited', response)
        key = limited.call_args.args[1]
        assert key.endswith(':ratelimit:anon:login:198.51.100.7')

    @contract(
        ('POST', '/users/renew'),
        ('POST', '/users/logout'),
        ('POST', '/users/discourse-redirect'),
        ('POST', '/users/update_preferred_language'),
        ('POST', '/users/account'),
    )
    def test_reserved_to_the_users(self, browser):
        for path in (
            '/users/renew',
            '/users/logout',
            '/users/discourse-redirect',
            '/users/update_preferred_language',
            '/users/account',
        ):
            response = browser.post(path, {}, status=403)
            check_snapshot('users_write_anonymous', response)


@pytest.mark.usefixtures('discourse')
class TestAccountWrites:
    @contract(('POST', '/users/account'))
    def test_wrong_current_password(self, browser):
        body = {'currentpassword': WRONG_PASSWORD, 'name': 'Other name'}
        response = browser.post('/users/account', body, user='contributor', status=400)
        check_snapshot('users_account_wrong_password', response)

    @contract(('POST', '/users/update_preferred_language'))
    def test_invalid_language(self, browser):
        response = browser.post(
            '/users/update_preferred_language',
            {'lang': 'xx'},
            user='contributor',
            status=422,
        )
        check_snapshot('users_update_preferred_language_invalid', response)


@pytest.mark.usefixtures('discourse')
class TestRegistrationWrites:
    @contract(('POST', '/users/register'))
    def test_invalid_registration(self, browser):
        response = browser.post('/users/register', {'username': 'x'}, status=422)
        check_snapshot('users_register_invalid', response)

    @contract(('POST', '/users/request_password_change'))
    def test_password_change_of_an_unknown_email(self, browser):
        response = browser.post(
            '/users/request_password_change',
            {'email': 'nobody@example.org'},
        )
        # the answer of an address of an account
        check_snapshot('users_request_password_change_unknown', response)
        assert response.json == {}

    @contract(('POST', '/users/request_password_change'))
    def test_password_change_of_an_account_not_validated(
        self, session, user_ids, browser
    ):
        user = session.get(User, user_ids['contributor2'])
        user.email_validated = False
        session.flush()
        with patch('c2corg_api.emails.email_service.EmailService._send_email') as send:
            response = browser.post(
                '/users/request_password_change',
                {'email': user.email},
            )
        # the link of the registration again, the answer of any address
        check_snapshot('users_request_password_change_not_validated', response)
        assert response.json == {}
        send.assert_called_once()

    @contract(
        ('POST', '/users/validate_register_email/{nonce}'),
        ('POST', '/users/validate_new_password/{nonce}'),
        ('POST', '/users/validate_change_email/{nonce}'),
    )
    def test_invalid_nonce(self, browser):
        for path in (
            '/users/validate_register_email/not-a-nonce',
            '/users/validate_new_password/not-a-nonce',
            '/users/validate_change_email/not-a-nonce',
        ):
            body = {'password': NEW_PASSWORD} if 'password' in path else {}
            response = browser.post(path, body, status=400)
            check_snapshot('users_invalid_nonce', response)


@pytest.mark.usefixtures('discourse')
class TestSsoWrites:
    @contract(('POST', '/sso_sync'), ('POST', '/sso_login'))
    def test_refused(self, browser):
        response = browser.post(
            '/sso_sync',
            {'sso_key': WRONG_SSO_SECRET, 'external_id': '1'},
            status=403,
        )
        check_snapshot('sso_sync_wrong_key', response)
        response = browser.post('/sso_login', {'token': WRONG_SSO_SECRET}, status=403)
        check_snapshot('sso_login_wrong_token', response)
