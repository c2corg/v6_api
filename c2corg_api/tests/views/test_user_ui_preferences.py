import datetime

import pytest

from c2corg_api.models.user import User
from c2corg_api.tests import (
    auth_headers,
    errors_of,
    get_error,
    post_json_with_token,
    send_json,
)
from c2corg_api.views import user_ui_preferences

PREFIX = '/users/ui-preferences'


def _patch(client, body, status=200, username='contributor'):
    headers = auth_headers(username=username)
    return send_json(client, 'patch', PREFIX, body, status=status, headers=headers)


def _values(store):
    """Return the stored preferences without their timestamps."""
    return {key: entry['v'] for key, entry in store.items()}


def test_get_unauthenticated(client):
    client.get(PREFIX, status=403)


def test_patch_unauthenticated(client):
    send_json(client, 'patch', PREFIX, {'a': 1}, status=403)


def test_get_empty(client):
    headers = auth_headers(username='contributor')
    response = client.get(PREFIX, status=200, headers=headers)
    assert response.json == {}
    assert response.headers['Cache-Control'] == 'private, no-cache'
    assert response.headers['ETag'].startswith('W/"')


def test_patch_sets_the_values_and_their_time(client, session, user_ids):
    before = datetime.datetime.now(datetime.UTC)
    body = {
        'onboarding.done': True,
        'site_notice.fr': '2026-12-01T08:12:00Z',
        'map': {'layers': ['a', 'b'], 'zoom': 12},
    }
    store = _patch(client, body).json
    assert _values(store) == body

    stored = datetime.datetime.fromisoformat(store['onboarding.done']['t'])
    assert before - datetime.timedelta(seconds=1) <= stored
    assert stored <= datetime.datetime.now(datetime.UTC)

    user = session.get(User, user_ids['contributor'])
    session.refresh(user)
    assert user.ui_preferences == store


def test_patch_merges_and_removes(client):
    _patch(client, {'a': 1, 'b': 2, 'c': 3})
    store = _patch(client, {'b': 20, 'c': None, 'd': 4}).json
    assert _values(store) == {'a': 1, 'b': 20, 'd': 4}


def test_patch_keeps_the_time_of_unchanged_keys(client):
    first = _patch(client, {'a': 1, 'b': 2}).json
    second = _patch(client, {'b': 3}).json
    assert second['a']['t'] == first['a']['t']


def test_patch_remove_unknown_key(client):
    assert _patch(client, {'nothing': None}).json == {}


def test_patch_users_are_separate(client):
    _patch(client, {'a': 1}, username='contributor')
    store = _patch(client, {'b': 2}, username='moderator').json
    assert _values(store) == {'b': 2}


def test_get_returns_the_store(client):
    store = _patch(client, {'a': [1, 2]}).json
    headers = auth_headers(username='contributor')
    assert client.get(PREFIX, status=200, headers=headers).json == store


def test_get_not_modified(client):
    _patch(client, {'a': 1})
    headers = auth_headers(username='contributor')
    etag = client.get(PREFIX, status=200, headers=headers).headers['ETag']

    response = client.get(
        PREFIX, status=304, headers={**headers, 'If-None-Match': etag}
    )
    assert response.headers['ETag'] == etag

    # changed on another device: the new store
    _patch(client, {'a': 2})
    response = client.get(
        PREFIX, status=200, headers={**headers, 'If-None-Match': etag}
    )
    assert response.headers['ETag'] != etag
    assert _values(response.json) == {'a': 2}


@pytest.mark.parametrize('key', ['', 'Upper', 'with space', 'slash/key', 'a' * 65, 'é'])
def test_patch_invalid_key(client, key):
    response = _patch(client, {'valid': 1, key: 1}, status=400)
    assert get_error(errors_of(response.json), key) is not None
    # nothing stored
    headers = auth_headers(username='contributor')
    assert client.get(PREFIX, status=200, headers=headers).json == {}


@pytest.mark.parametrize(
    'value', ['a\x00', ['a', 'b\x00'], {'a': {'b\x00': 1}}, {'a\x00': 1}]
)
def test_patch_nul_character(client, value):
    # refused by JSONB: a 400, not a 500 at the flush
    response = _patch(client, {'a': value}, status=400)
    assert get_error(errors_of(response.json), 'a') is not None


@pytest.mark.parametrize('body', [{}, [], ['a']])
def test_patch_not_an_object(client, body):
    response = _patch(client, body, status=400)
    assert get_error(errors_of(response.json), 'body') is not None


@pytest.mark.parametrize('body', ['a', 1])
def test_patch_scalar(client, body):
    # neither an object nor an array: refused for every route (extract_body)
    _patch(client, body, status=422)


def test_patch_invalid_json(client):
    headers = auth_headers(username='contributor')
    headers['Content-Type'] = 'application/json'
    client.patch(PREFIX, '{"a": ', headers=headers, status=422)


def test_patch_too_many_keys(client, monkeypatch):
    monkeypatch.setattr(user_ui_preferences, 'MAX_KEYS', 3)
    _patch(client, {'a': 1, 'b': 2, 'c': 3})
    # replacing or removing keys is still possible when full
    _patch(client, {'a': 10, 'c': None})
    _patch(client, {'c': 3})

    response = _patch(client, {'d': 4}, status=400)
    assert get_error(errors_of(response.json), 'body') is not None
    # in one request
    _patch(client, {'a': None, 'b': None, 'c': None})
    _patch(client, {'a': 1, 'b': 2, 'c': 3, 'd': 4}, status=400)


def test_patch_too_large(client):
    _patch(client, {'a': 'x' * 8000})
    response = _patch(client, {'b': 'x' * 9000}, status=400)
    assert get_error(errors_of(response.json), 'body') is not None

    headers = auth_headers(username='contributor')
    store = client.get(PREFIX, status=200, headers=headers).json
    assert list(store) == ['a']


def test_patch_not_rate_limited(client, session, user_ids):
    _patch(client, {'a': 1})
    user = session.get(User, user_ids['contributor'])
    session.refresh(user)
    # PATCH is not a write of the topoguide: not counted by the rate limiting
    assert user.ratelimit_remaining is None


def test_sign_in_response(client, tokens):
    _patch(client, {'a': 1})
    body = post_json_with_token(client, '/users/renew', tokens['contributor'])
    assert _values(body['ui_preferences']) == {'a': 1}
