import http.client

import pytest

from c2corg_api.scripts import smoke

SHA = '0123456789abcdef0123456789abcdef01234567'
HEALTH = {'version': SHA, 'pg': 'ok', 'es': 'ok', 'redis': 'ok'}


def fake(responses):
    def get_json(base_url, path):
        response = responses[path.split('?')[0]]
        if isinstance(response, Exception):
            raise response
        return response

    return get_json


GOOD = {
    '/health': (200, HEALTH),
    '/waypoints': (200, {'documents': [{'document_id': 1}]}),
    '/search': (200, {}),
}


def test_all_good(monkeypatch):
    monkeypatch.setattr(smoke, 'get_json', fake(GOOD))
    assert smoke.check('http://x') == []
    assert smoke.check('http://x', revision=SHA) == []


def test_old_revision(monkeypatch):
    monkeypatch.setattr(smoke, 'get_json', fake(GOOD))
    problems = smoke.check('http://x', revision='f' * 40)
    assert len(problems) == 1 and 'expected' in problems[0]


def test_component_down_and_empty_waypoints(monkeypatch):
    responses = {
        **GOOD,
        '/health': (200, {**HEALTH, 'es': 'error'}),
        '/waypoints': (200, {'documents': []}),
        '/search': (500, None),
    }
    monkeypatch.setattr(smoke, 'get_json', fake(responses))
    assert len(smoke.check('http://x')) == 3


def test_unreachable(monkeypatch):
    err = ConnectionRefusedError('refused')
    monkeypatch.setattr(smoke, 'get_json', fake({k: err for k in GOOD}))
    assert len(smoke.check('http://x')) == 3


def test_main_exit_status(monkeypatch, capsys):
    monkeypatch.setattr(smoke, 'get_json', fake(GOOD))
    smoke.main(['smoke'])
    assert 'Smoke test ok' in capsys.readouterr().out
    monkeypatch.setattr(smoke, 'get_json', fake({**GOOD, '/search': (500, None)}))
    with pytest.raises(SystemExit) as e:
        smoke.main(['smoke', 'http://x'])
    assert e.value.code == smoke.EXIT_FAILED
    with pytest.raises(SystemExit) as e:
        smoke.main(['smoke', '--bogus'])
    assert e.value.code == smoke.EXIT_USAGE


def test_revision_compares_every_character(monkeypatch):
    monkeypatch.setattr(smoke, 'get_json', fake(GOOD))
    assert smoke.check('http://x', revision=SHA[:7]) == []
    assert smoke.check('http://x', revision=SHA[:7] + 'ffff') != []


def test_incomplete_response(monkeypatch):
    err = http.client.IncompleteRead(b'')
    monkeypatch.setattr(smoke, 'get_json', fake({k: err for k in GOOD}))
    assert len(smoke.check('http://x')) == 3
