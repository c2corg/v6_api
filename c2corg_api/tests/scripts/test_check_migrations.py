import importlib.util
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / 'scripts' / 'check_migrations.py'
_spec = importlib.util.spec_from_file_location('check_migrations', _SCRIPT)
cm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cm)

HEADER = 'revision = {rev!r}\ndown_revision = {down!r}\n'


def _migration(directory, rev, down, upgrade='pass', downgrade='pass', extra=''):
    (directory / f'{rev}_x.py').write_text(
        HEADER.format(rev=rev, down=down)
        + extra
        + f'\ndef upgrade():\n    {upgrade}\n\ndef downgrade():\n    {downgrade}\n'
    )


def test_real_migrations_have_a_single_head():
    assert len(cm.find_heads(cm.DEFAULT_VERSIONS_DIR)) == 1


def test_single_head(tmp_path):
    _migration(tmp_path, 'a', None)
    _migration(tmp_path, 'b', 'a')
    assert cm.find_heads(tmp_path) == ['b']
    assert cm.check(tmp_path) == []


def test_two_heads(tmp_path):
    _migration(tmp_path, 'a', None)
    _migration(tmp_path, 'b', 'a')
    _migration(tmp_path, 'c', 'a')
    assert cm.find_heads(tmp_path) == ['b', 'c']
    assert 'alembic heads' in cm.check(tmp_path)[0]


def test_merge_migration_makes_a_single_head(tmp_path):
    _migration(tmp_path, 'a', None)
    _migration(tmp_path, 'b', 'a')
    _migration(tmp_path, 'c', 'a')
    _migration(tmp_path, 'd', ('b', 'c'))
    assert cm.find_heads(tmp_path) == ['d']


@pytest.mark.parametrize(
    'statement',
    [
        "op.drop_table('t')",
        "op.drop_column('t', 'c')",
        "op.rename_table('t', 'u')",
        "op.alter_column('t', 'c', new_column_name='d')",
        "op.execute('ALTER TABLE t DROP COLUMN c')",
        "op.execute('alter table t rename to u')",
        "op.execute('DROP TABLE t')",
        "op.execute(f'DROP SCHEMA {name}')",
    ],
)
def test_destructive_upgrade_is_found(statement):
    source = f'def upgrade():\n    {statement}\n'
    assert len(cm.find_destructive(source)) == 1


@pytest.mark.parametrize(
    'statement',
    [
        "op.add_column('t', sa.Column('c', sa.Integer()))",
        "op.alter_column('t', 'c', nullable=True)",
        "op.create_index('i', 't', ['c'])",
        "op.execute('CREATE OR REPLACE VIEW v AS SELECT 1')",
    ],
)
def test_additive_upgrade_is_fine(statement):
    assert cm.find_destructive(f'def upgrade():\n    {statement}\n') == []


def test_downgrade_may_drop():
    source = (
        "def upgrade():\n    pass\n\ndef downgrade():\n    op.drop_column('t', 'c')\n"
    )
    assert cm.find_destructive(source) == []


def test_allow_reason():
    assert cm.allow_reason('# cd: allow-destructive column unused since v6.40\n') == (
        'column unused since v6.40'
    )
    assert cm.allow_reason('# cd: allow-destructive\n') is None
    assert cm.allow_reason('x = 1\n') is None


def test_new_destructive_migration_is_refused_unless_annotated(tmp_path):
    _migration(tmp_path, 'a', None)
    _migration(tmp_path, 'b', 'a', upgrade="op.drop_column('t', 'c')")
    _migration(
        tmp_path,
        'c',
        'b',
        upgrade="op.drop_column('t', 'd')",
        extra='# cd: allow-destructive unused since v6.40\n',
    )
    errors = cm.check(tmp_path, [tmp_path / 'b_x.py', tmp_path / 'c_x.py'])
    assert len(errors) == 1
    assert errors[0].startswith('b_x.py')


def test_only_new_migrations_are_checked(tmp_path):
    _migration(tmp_path, 'a', None, upgrade="op.drop_column('t', 'c')")
    assert cm.check(tmp_path, []) == []


def _git(cwd, *args):
    subprocess.run(  # nosec B603 B607
        ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def test_added_migrations_since_base(tmp_path):
    versions = tmp_path / 'versions'
    versions.mkdir()
    _git(tmp_path, 'init', '-q', '-b', 'master')
    _migration(versions, 'a', None)
    _git(tmp_path, 'add', '.')
    _git(tmp_path, 'commit', '-q', '-m', 'base')
    _git(tmp_path, 'checkout', '-q', '-b', 'feature')
    _migration(versions, 'b', 'a', upgrade="op.drop_table('t')")
    _git(tmp_path, 'add', '.')
    _git(tmp_path, 'commit', '-q', '-m', 'feature')

    assert cm.added_migrations('master', versions) == [versions / 'b_x.py']
    assert cm.main(['--base', 'master', str(versions)]) == 1
    assert cm.main([str(versions)]) == 0


def test_docstrings_and_other_strings_are_not_sql():
    source = (
        'def upgrade():\n'
        '    """Renames nothing, does not DROP TABLE."""\n'
        "    message = 'rename the drop'\n"
        "    op.add_column('t', sa.Column('c', sa.String(), comment='RENAME me'))\n"
    )
    assert cm.find_destructive(source) == []


def test_sql_in_text_and_enum_rename_are_found():
    source = (
        "def upgrade():\n    conn.execute(text('ALTER TYPE e RENAME VALUE a TO b'))\n"
    )
    assert len(cm.find_destructive(source)) == 1


def test_annotated_revisions(tmp_path):
    (tmp_path / 'a.py').write_text(
        "revision: str = 'a'\ndown_revision: str | None = None\n"
    )
    (tmp_path / 'b.py').write_text("revision: str = 'b'\ndown_revision: str = 'a'\n")
    assert cm.find_heads(tmp_path) == ['b']


def test_reason_must_be_on_the_line_of_the_marker():
    source = '# cd: allow-destructive\ndef upgrade():\n    pass\n'
    assert cm.allow_reason(source) is None


def test_marker_in_a_string_is_not_a_comment():
    source = (
        'def upgrade():\n'
        '    """Write `# cd: allow-destructive <reason>` to allow it."""\n'
        "    op.execute('# cd: allow-destructive because')\n"
    )
    assert cm.allow_reason(source) is None
    assert cm.allow_reason(source + '# cd: allow-destructive ok\n') == 'ok'
