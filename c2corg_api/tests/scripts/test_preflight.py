import pytest

from c2corg_api.scripts import preflight
from c2corg_api.scripts.preflight import REQUIREMENTS, check_environment, read_variable

GOOD = {r.name: f'value-of-{r.name}' for r in REQUIREMENTS}


def test_complete_environment():
    assert check_environment(GOOD) == []


def test_missing_variables_are_listed():
    env = {k: v for k, v in GOOD.items() if k not in ('db_password', 'jwt_secret_key')}
    problems = check_environment(env)
    assert [p.split(':')[0] for p in problems] == ['db_password', 'jwt_secret_key']


def test_empty_variable_is_missing():
    assert check_environment({**GOOD, 'db_host': ''})[0].startswith('db_host: not set')


def test_placeholder_is_refused():
    env = {**GOOD, 'jwt_secret_key': 'CHANGE_ME_TO_A_REAL_SECRET______'}  # nosec B105
    assert check_environment(env) == ['jwt_secret_key: still a placeholder']


def test_forum_secrets_not_needed_without_forum():
    env = {k: v for k, v in GOOD.items() if not k.startswith('discourse_')}
    assert len(check_environment(env)) == 2
    assert check_environment({**env, 'discourse_enabled': 'false'}) == []


def test_captcha_secret_not_needed_when_skipped():
    env = {k: v for k, v in GOOD.items() if k != 'recaptcha_secret_key'}
    assert len(check_environment(env)) == 1
    assert check_environment({**env, 'skip_captcha_validation': 'true'}) == []


def test_file_variable(tmp_path):
    secret = tmp_path / 'secret'
    secret.write_text('s3cret\n')
    assert read_variable('K', {'K_FILE': str(secret)}) == ('s3cret', None)
    # the variable itself wins
    assert read_variable('K', {'K': 'v', 'K_FILE': str(secret)}) == ('v', None)
    env = {k: v for k, v in GOOD.items() if k != 'db_password'}
    assert check_environment({**env, 'db_password_FILE': str(secret)}) == []


def test_unreadable_or_empty_file(tmp_path):
    empty = tmp_path / 'empty'
    empty.write_text('\n')
    assert read_variable('K', {'K_FILE': str(tmp_path / 'nope')})[1] == (
        'K_FILE cannot be read (FileNotFoundError)'
    )
    assert read_variable('K', {'K_FILE': str(empty)}) == (None, 'K_FILE is empty')


def test_main_exit_status_and_message(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        preflight.os, 'environ', {k: v for k, v in GOOD.items() if k != 'db_host'}
    )
    try:
        preflight.main(['preflight'])
    except SystemExit as e:
        assert e.code == preflight.EXIT_MISSING_ENV
    err = capsys.readouterr().err
    assert 'db_host' in err and 'FAILED' in err


def test_dotenv_cannot_give_what_env_default_defines(monkeypatch, capsys, tmp_path):
    # entrypoint.sh: `env_replace config/env.default --keep-env .env`: the first file
    # wins, so the default is what is rendered, whatever `.env` says
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'env.default').write_text('db_host="localhost"\n')
    (tmp_path / '.env').write_text('db_host=from_dotenv\n')
    monkeypatch.setattr(
        preflight.os, 'environ', {k: v for k, v in GOOD.items() if k != 'db_host'}
    )
    with pytest.raises(SystemExit) as e:
        preflight.main(['preflight'])
    assert e.value.code == preflight.EXIT_MISSING_ENV
    assert 'db_host' in capsys.readouterr().err


def test_file_variable_of_the_dotenv_file_counts(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'env.default').write_text('db_host="localhost"\n')
    (tmp_path / 'secret').write_text('dbhost.internal\n')
    (tmp_path / '.env').write_text(f'db_host_FILE={tmp_path / "secret"}\n')
    monkeypatch.setattr(
        preflight.os, 'environ', {k: v for k, v in GOOD.items() if k != 'db_host'}
    )
    preflight.main(['preflight'])
    assert 'Environment: ok' in capsys.readouterr().out


def test_main_ok(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(preflight.os, 'environ', GOOD)
    preflight.main(['preflight'])
    assert 'Environment: ok' in capsys.readouterr().out


def _es_check(monkeypatch, live):
    from c2corg_api.search import index_meta

    monkeypatch.setattr('c2corg_api.config.get_appsettings', lambda uri: {})
    monkeypatch.setattr('c2corg_api.search.configure_es_from_config', lambda s: None)
    versions = live if isinstance(live, dict) else {'c2corg_w': live, 'c2corg_r': live}
    monkeypatch.setattr(index_meta, 'get_mapping_versions', lambda: versions)
    return preflight.check_es_mapping('x.ini')


def test_es_mapping_version_status(monkeypatch):
    from c2corg_api.search import index_meta as meta

    current = meta.ES_MAPPING_VERSION
    assert _es_check(monkeypatch, current)[0] == preflight.EXIT_OK
    assert _es_check(monkeypatch, None)[0] == preflight.EXIT_NO_MAPPING_VERSION
    assert (
        _es_check(monkeypatch, current - 1)[0] == preflight.EXIT_MAPPING_VERSION_DIFFERS
    )
    assert (
        _es_check(monkeypatch, current + 1)[0] == preflight.EXIT_MAPPING_VERSION_DIFFERS
    )


def test_es_indices_that_disagree_are_refused(monkeypatch):
    from c2corg_api.search import index_meta as meta

    status = _es_check(
        monkeypatch,
        {'c2corg_w': meta.ES_MAPPING_VERSION + 1, 'c2corg_r': meta.ES_MAPPING_VERSION},
    )
    assert status[0] == preflight.EXIT_MAPPING_VERSION_DIFFERS
    assert _es_check(monkeypatch, {'c2corg_w': None, 'c2corg_r': 1})[0] == (
        preflight.EXIT_NO_MAPPING_VERSION
    )
    assert _es_check(monkeypatch, {})[0] == preflight.EXIT_NO_MAPPING_VERSION
