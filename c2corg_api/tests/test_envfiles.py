from c2corg_api.envfiles import file_values, known_names


def test_known_names(tmp_path):
    path = tmp_path / 'env.default'
    path.write_text('db_password="test"\nother=1\n')
    assert known_names([path]) == {'db_password', 'other'}


def test_file_value_of_a_known_name(tmp_path):
    secret = tmp_path / 'secret'
    secret.write_text('s3cret\n')
    environ = {'db_password_FILE': str(secret)}
    assert file_values(environ, {'db_password'}) == {'db_password': 's3cret'}


def test_unknown_name_is_ignored(tmp_path):
    cert = tmp_path / 'cert'
    cert.write_text('x')
    assert file_values({'SSL_CERT_FILE': str(cert)}, {'db_password'}) == {}


def test_the_variable_wins(tmp_path):
    secret = tmp_path / 'secret'
    secret.write_text('from file')
    environ = {'db_password': 'v', 'db_password_FILE': str(secret)}
    assert file_values(environ, {'db_password'}) == {}


def test_empty_unreadable_or_binary_file_gives_nothing(tmp_path):
    empty = tmp_path / 'empty'
    empty.write_text('\n')
    binary = tmp_path / 'binary'
    binary.write_bytes(b'\xff\xfe\x00')
    for path in (empty, binary, tmp_path / 'missing', tmp_path):
        environ = {'db_password_FILE': str(path), 'db_password': ''}
        assert file_values(environ, {'db_password'}) == {}
