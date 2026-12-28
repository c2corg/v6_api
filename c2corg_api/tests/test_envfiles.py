import os

from c2corg_api.envfiles import load_env_files


def test_keep_env_the_environment_wins_and_defaults_use_it(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'environ', {'ui_url': 'https://www.example.org'})
    default = tmp_path / 'env.default'
    default.write_text('ui_url="https://demo"\ncors="${ui_url} https://other"\n')

    env = load_env_files([str(default)], override=False)

    assert env['ui_url'] == 'https://www.example.org'
    assert env['cors'] == 'https://www.example.org https://other'


def test_override_the_files_win_over_the_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'environ', {'ui_url': 'https://www.example.org'})
    default = tmp_path / 'env.default'
    default.write_text('ui_url="https://demo"\ncors="${ui_url} https://other"\n')

    env = load_env_files([str(default)], override=True)

    assert env['ui_url'] == 'https://demo'
    assert env['cors'] == 'https://demo https://other'


def test_keep_env_the_first_file_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'environ', {})
    first = tmp_path / 'env.default'
    first.write_text('a="first"\n')
    second = tmp_path / '.env'
    second.write_text('a="second"\nb="only in second"\n')

    env = load_env_files([str(first), str(second)], override=False)

    assert (env['a'], env['b']) == ('first', 'only in second')


def test_missing_env_file_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'environ', {'kept': '1'})
    assert load_env_files([str(tmp_path / '.env')], override=False) == {'kept': '1'}
