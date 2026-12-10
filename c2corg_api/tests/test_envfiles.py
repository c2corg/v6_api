import pytest

from c2corg_api.envfiles import (
    file_values,
    known_names,
    load_env_files,
    resolved_files,
)


def test_known_names(tmp_path):
    path = tmp_path / 'env.default'
    path.write_text('db_password="test"\nother=1\n')
    assert known_names([path]) == {'db_password', 'other'}


def test_file_value_of_a_known_name(tmp_path):
    secret = tmp_path / 'secret'
    secret.write_text('s3cret\n')
    environ = {'db_password_FILE': str(secret)}
    assert file_values(environ, {'db_password'}) == {'db_password': 's3cret'}  # nosec B105


def test_unknown_name_is_ignored(tmp_path):
    cert = tmp_path / 'cert'
    cert.write_text('x')
    assert file_values({'SSL_CERT_FILE': str(cert)}, {'db_password'}) == {}


def test_the_variable_wins(tmp_path):
    secret = tmp_path / 'secret'
    secret.write_text('from file')
    environ = {'db_password': 'v', 'db_password_FILE': str(secret)}  # nosec B105
    assert file_values(environ, {'db_password'}) == {}


def test_empty_unreadable_or_binary_file_gives_nothing(tmp_path):
    empty = tmp_path / 'empty'
    empty.write_text('\n')
    binary = tmp_path / 'binary'
    binary.write_bytes(b'\xff\xfe\x00')
    for path in (empty, binary, tmp_path / 'missing', tmp_path):
        environ = {'db_password_FILE': str(path), 'db_password': ''}  # nosec B105
        assert file_values(environ, {'db_password'}) == {}


def test_file_variable_given_by_an_env_file(tmp_path):
    secret = tmp_path / 'secret'
    secret.write_text('s3cret')
    default = tmp_path / 'env.default'
    default.write_text('db_password="test"\n')
    dotenv = tmp_path / '.env'
    dotenv.write_text(f'db_password_FILE={secret}\n')
    assert resolved_files([default, dotenv], {}) == {'db_password': 's3cret'}  # nosec B105
    # the environment wins
    assert resolved_files([default, dotenv], {'db_password': 'v'}) == {}  # nosec B105


@pytest.mark.parametrize('override', [False, True])
def test_file_values_are_used_by_the_dependent_defaults(
    tmp_path, monkeypatch, override
):
    monkeypatch.delenv('ui_url', raising=False)
    monkeypatch.delenv('cors', raising=False)
    secret = tmp_path / 'url'
    secret.write_text('https://www.example.org')
    default = tmp_path / 'env.default'
    default.write_text('ui_url="https://demo"\ncors="${ui_url} https://other"\n')
    monkeypatch.setenv('ui_url_FILE', str(secret))

    env = load_env_files([str(default)], override=override)

    assert env['ui_url'] == 'https://www.example.org'
    assert env['cors'] == 'https://www.example.org https://other'
    monkeypatch.delenv('ui_url')
    monkeypatch.delenv('cors')


def test_missing_env_file_is_ignored(tmp_path):
    assert load_env_files([str(tmp_path / '.env')], override=False)
