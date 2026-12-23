from unittest.mock import MagicMock, patch

import pytest

from c2corg_api.models.user import User
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.search import index_name, search_documents
from c2corg_api.security.discourse_client import APIDiscourseClient
from c2corg_api.tests import (
    assert_body_equal,
    assert_errors_contain,
    errors_of,
    extract_nonce,
    get_json_with_contributor,
    get_json_with_token,
    post_json_with_contributor,
    post_json_with_token,
    send_json,
    sync_es_queue,
)
from c2corg_api.tests.views import scenarios
from c2corg_api.tests.views.test_user import (
    PREFIX,
    forum_username_tests,
    login,
    user_locks,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.usefixtures('discourse')


def _update_account_field_discourse_up(discourse, client, passwords, field, value):
    url = '/users/account'
    currentpassword = passwords['contributor']

    data = {'currentpassword': currentpassword}
    data[field] = value
    post_json_with_contributor(client, url, data, status=200)

    assert 1 == int(discourse.client.sso_sync.called_count)


def _update_account_field_discourse_down(
    discourse, client, settings, passwords, field, value
):
    discourse.down()

    url = '/users/account'
    currentpassword = passwords['contributor']

    data = {'currentpassword': currentpassword}
    data[field] = value
    post_json_with_contributor(client, url, data, status=500)

    assert 1 == int(discourse.client.sso_sync.called_count)


def test_read_account_info(client):
    url = '/users/account'
    body = get_json_with_contributor(client, url, status=200)
    assert_body_equal(body, 'name', 'Contributor')
    assert_body_equal(body, 'email', 'contributor@camptocamp.org')
    assert_body_equal(body, 'forum_username', 'contributor')
    assert_body_equal(body, 'is_profile_public', False)


def test_read_account_info_blocked_account(client, session, user_ids):
    contributor = session.get(User, user_ids['contributor'])
    contributor.blocked = True
    session.flush()

    body = get_json_with_contributor(client, '/users/account', status=403)
    assert_errors_contain(body, 'Forbidden', 'account blocked')


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_update_account_email_discourse_up(
    _send_email, client, session, user_ids, passwords, discourse
):
    new_email = 'superemail@localhost.localhost'
    _update_account_field_discourse_up(discourse, client, passwords, 'email', new_email)

    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    assert user.email_to_validate == new_email
    assert user.email != new_email

    # the confirmation to the new address, the notice to the current one
    assert _send_email.call_count == 2

    # Simulate confirmation email validation
    nonce = extract_nonce(_send_email, 'validate_change_email')
    url_api_validation = f'/users/validate_change_email/{nonce}'
    send_json(client, 'post', url_api_validation, {}, status=200)

    session.expunge(user)
    user = session.get(User, user_id)
    assert user.email == new_email
    assert user.validation_nonce is None


def test_update_account_email_discourse_down(client, settings, passwords, discourse):
    new_email = 'superemail@localhost.localhost'
    _update_account_field_discourse_down(
        discourse, client, settings, passwords, 'email', new_email
    )


def _forum_answers(discourse, settings, by_external_id_status):
    """Use the real client, with a forum whose lookup of the account answers so."""
    calls = []

    def answer(verb, url, **kwargs):
        calls.append((verb, url))
        response = MagicMock(status_code=by_external_id_status, reason='error')
        response.ok = by_external_id_status == 200
        response.headers = {'content-type': 'application/json; charset=utf-8'}
        if '/users/by-external/' in url:
            response.json.return_value = {'user': {'id': 42}}
        else:
            response.json.return_value = {'id': 42}
        if not response.ok:
            response.json.side_effect = ValueError
        return response

    discourse.use(APIDiscourseClient(settings))
    return calls, patch('pydiscourse.client.requests.request', side_effect=answer)


def test_update_account_name_without_forum_account(
    client, session, user_ids, passwords, queue_config, discourse, settings
):
    """Change the name of a user without a forum account, creating nothing."""
    calls, forum = _forum_answers(discourse, settings, 404)
    with forum:
        data = {'currentpassword': passwords['contributor'], 'name': 'changed'}
        post_json_with_contributor(client, '/users/account', data, status=200)

    assert [verb for verb, _ in calls] == ['GET']
    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    session.refresh(user)
    assert user.name == 'changed'

    # the search index and the cache version still follow the change
    sync_es_queue(session, queue_config)
    search_doc = search_documents[USERPROFILE_TYPE].get(
        id=user_id, index=index_name(USERPROFILE_TYPE)
    )
    assert search_doc['title_en'] == 'changed contributor'
    scenarios.check_cache_version(session, user_id, 3)


def test_update_account_name_forum_account_synced(
    client, session, user_ids, passwords, queue_config, discourse, settings
):
    """Sync the forum account when there is one."""
    calls, forum = _forum_answers(discourse, settings, 200)
    with forum:
        data = {'currentpassword': passwords['contributor'], 'name': 'changed'}
        post_json_with_contributor(client, '/users/account', data, status=200)

    assert [verb for verb, _ in calls] == ['GET', 'POST']


def test_update_account_name_forum_error(
    client, session, user_ids, passwords, discourse, settings
):
    """Refuse the change when the forum fails, as before."""
    calls, forum = _forum_answers(discourse, settings, 502)
    with forum:
        data = {'currentpassword': passwords['contributor'], 'name': 'changed'}
        post_json_with_contributor(client, '/users/account', data, status=500)

    assert [verb for verb, _ in calls] == ['GET']


def test_update_account_name_discourse_up(
    client, session, user_ids, passwords, queue_config, discourse
):
    _update_account_field_discourse_up(discourse, client, passwords, 'name', 'changed')

    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    assert user.name == 'changed'

    # check that the search index is updated with the new name
    sync_es_queue(session, queue_config)
    search_doc = search_documents[USERPROFILE_TYPE].get(
        id=user_id, index=index_name(USERPROFILE_TYPE)
    )

    # and check that the cache version of the user profile was updated
    # (from 2: creating the profile version of the test data bumped it)
    scenarios.check_cache_version(session, user_id, 3)

    assert search_doc['c2corg_doc_type'] is not None
    assert search_doc['title_en'] == 'changed contributor'


def test_update_account_name_discourse_down(client, settings, passwords, discourse):
    _update_account_field_discourse_down(
        discourse, client, settings, passwords, 'name', 'changed'
    )


def test_update_account_forum_username_validity(client, passwords):
    url = '/users/account'
    i = 0
    for forum_username, value in forum_username_tests.items():
        i += 1
        body = {
            'currentpassword': passwords['contributor'],
            'forum_username': forum_username,
        }
        if value is False:
            post_json_with_contributor(client, url, body, status=200)
        else:
            # the schema checks it: 422
            json = post_json_with_contributor(client, url, body, status=422)
            assert errors_of(json)[0]['description'] == value


def test_update_account_forum_username_unique(client, passwords):
    url = '/users/account'

    data = {
        'currentpassword': passwords['contributor'],
        'forum_username': 'unique',
    }
    post_json_with_contributor(client, url, data, status=200)

    data = {
        'currentpassword': passwords['contributor2'],
        'forum_username': 'Unique',
    }
    json = post_json_with_contributor(
        client, url, data, status=422, username='contributor2'
    )
    assert errors_of(json)[0]['description'] == 'Already used forum name'


def test_update_account_forum_username_discourse_up(
    client, session, user_ids, passwords, discourse
):
    _update_account_field_discourse_up(
        discourse, client, passwords, 'forum_username', 'changed'
    )

    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    assert user.forum_username == 'changed'


def test_update_account_forum_username_discourse_down(
    client, settings, passwords, discourse
):
    _update_account_field_discourse_down(
        discourse, client, settings, passwords, 'forum_username', 'changed'
    )


def test_update_is_profile_public_discourse_down(client, session, user_ids, passwords):
    data = {
        'currentpassword': passwords['contributor'],
        'is_profile_public': True,
    }
    post_json_with_contributor(client, '/users/account', data, status=200)

    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    assert user.is_profile_public is True


def test_update_account_newpassword_too_weak(client, passwords):
    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'alllowercase1',  # nosec - test fixture
    }
    body = post_json_with_contributor(client, '/users/account', data, status=422)
    assert_errors_contain(body, 'newpassword')


def test_update_account_newpassword_success(client, session, user_ids, passwords):
    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    initial_encoded_password = user.password

    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'New$Password1',  # nosec - test fixture
    }
    post_json_with_contributor(client, '/users/account', data, status=200)

    session.expunge(user)
    user = session.get(User, user_id)
    assert initial_encoded_password != user.password


def _two_sessions(client, settings, passwords):
    """Log the contributor in twice; return the two tokens."""
    return [
        login(client, settings, passwords, 'contributor').json['token']
        for _ in range(2)
    ]


def test_password_change_ends_the_other_sessions(
    client, settings, user_ids, passwords, discourse
):
    token, other_token = _two_sessions(client, settings, passwords)

    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'New$Password1',  # nosec - test fixture
    }
    post_json_with_token(client, '/users/account', token, data)

    get_json_with_token(client, '/users/account', token, status=200)
    get_json_with_token(client, '/users/account', other_token, status=401)
    discourse.client.logout.assert_called_once_with(user_ids['contributor'])


def test_password_change_with_the_forum_down(client, settings, passwords, discourse):
    discourse.down()
    token, other_token = _two_sessions(client, settings, passwords)

    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'New$Password1',  # nosec - test fixture
    }
    post_json_with_token(client, '/users/account', token, data)

    get_json_with_token(client, '/users/account', other_token, status=401)


def test_password_change_locks_the_user(
    client,
    settings,
    passwords,
    discourse,
    user_locks,  # noqa: F811
):
    # the revocation waits for a renewal running at the same time
    token, _ = _two_sessions(client, settings, passwords)
    user_locks.clear()

    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'New$Password1',  # nosec - test fixture
    }
    post_json_with_token(client, '/users/account', token, data)
    assert len(user_locks) == 1


def test_other_changes_keep_the_sessions(client, settings, passwords, discourse):
    token, other_token = _two_sessions(client, settings, passwords)

    data = {'currentpassword': passwords['contributor'], 'name': 'Contributor 2'}
    post_json_with_token(client, '/users/account', token, data)

    get_json_with_token(client, '/users/account', other_token, status=200)
    discourse.client.logout.assert_not_called()


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_email_change_ends_the_other_sessions(
    _send_email, client, settings, user_ids, passwords, discourse
):
    token, other_token = _two_sessions(client, settings, passwords)
    data = {
        'currentpassword': passwords['contributor'],
        'email': 'superemail@localhost.localhost',
    }
    post_json_with_token(client, '/users/account', token, data)
    # only the confirmation ends the sessions
    get_json_with_token(client, '/users/account', other_token, status=200)

    nonce = extract_nonce(_send_email, 'validate_change_email')
    post_json_with_token(client, f'/users/validate_change_email/{nonce}', token)

    get_json_with_token(client, '/users/account', token, status=200)
    get_json_with_token(client, '/users/account', other_token, status=401)
    discourse.client.logout.assert_called_once_with(user_ids['contributor'])


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_email_change_confirmed_logged_out_ends_all_sessions(
    _send_email, client, settings, passwords, discourse
):
    token, other_token = _two_sessions(client, settings, passwords)
    data = {
        'currentpassword': passwords['contributor'],
        'email': 'superemail@localhost.localhost',
    }
    post_json_with_token(client, '/users/account', token, data)

    nonce = extract_nonce(_send_email, 'validate_change_email')
    send_json(client, 'post', f'/users/validate_change_email/{nonce}', {})

    get_json_with_token(client, '/users/account', token, status=401)
    get_json_with_token(client, '/users/account', other_token, status=401)


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_email_change_confirmed_by_another_user_keeps_no_session(
    _send_email, client, settings, passwords, tokens, discourse
):
    token, other_token = _two_sessions(client, settings, passwords)
    data = {
        'currentpassword': passwords['contributor'],
        'email': 'superemail@localhost.localhost',
    }
    post_json_with_token(client, '/users/account', token, data)

    nonce = extract_nonce(_send_email, 'validate_change_email')
    url = f'/users/validate_change_email/{nonce}'
    post_json_with_token(client, url, tokens['moderator'])

    get_json_with_token(client, '/users/account', token, status=401)
    get_json_with_token(client, '/users/account', tokens['moderator'], status=200)


def test_update_preferred_lang(client, session, user_ids):
    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    assert user.lang == 'fr'

    request_body = {'lang': 'en'}
    url = PREFIX + '/update_preferred_language'
    post_json_with_contributor(client, url, request_body, status=200)

    session.expunge(user)
    user = session.get(User, user_id)
    assert user.lang == 'en'


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_email_change_tells_the_current_address(
    _send_email, client, session, user_ids, passwords
):
    data = {'currentpassword': passwords['contributor'], 'email': 'new@example.org'}
    post_json_with_contributor(client, '/users/account', data, status=200)

    confirmation, notice = _send_email.call_args_list
    assert confirmation.args[0] == 'new@example.org'
    assert notice.args[0] == 'contributor@camptocamp.org'
    body = notice.kwargs['body']
    assert 'n***@example.org' in body
    assert 'new@example.org' not in body
    assert 'http://localhost:6553/auth' in body


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_password_change_tells_the_user(_send_email, client, passwords):
    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'New$Password1',  # nosec - test fixture
    }
    post_json_with_contributor(client, '/users/account', data, status=200)

    _send_email.assert_called_once()
    notice = _send_email.call_args
    assert notice.args[0] == 'contributor@camptocamp.org'
    assert '"contributor"' in notice.kwargs['body']
    assert 'http://localhost:6553/auth' in notice.kwargs['body']


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_name_change_sends_no_notice(_send_email, client, passwords):
    data = {'currentpassword': passwords['contributor'], 'name': 'Other name'}
    post_json_with_contributor(client, '/users/account', data, status=200)

    _send_email.assert_not_called()


@patch(
    'c2corg_api.emails.email_service.EmailService._send_email',
    side_effect=OSError('smtp down'),
)
def test_password_change_without_the_notice(
    _send_email, client, session, user_ids, passwords
):
    user = session.get(User, user_ids['contributor'])
    initial_encoded_password = user.password
    data = {
        'currentpassword': passwords['contributor'],
        'newpassword': 'New$Password1',  # nosec - test fixture
    }
    # the notice is lost, the change stays
    post_json_with_contributor(client, '/users/account', data, status=200)

    session.expunge(user)
    assert session.get(User, user_ids['contributor']).password != (
        initial_encoded_password
    )
