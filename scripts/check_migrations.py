#!/usr/bin/env python3
"""Checks the alembic migrations, for the continuous deployment of the API.

The API is deployed alone: `alembic upgrade head` runs while the previous version
still serves, and nothing is rolled back afterwards. So the schema must stay
compatible with the previous version (expand/contract):

  1. there is a single head (a merge migration is missing otherwise);
  2. a migration added since the base branch must not drop or rename what the
     previous version reads or writes: drop_table, drop_column, rename_table,
     alter_column(new_column_name=...), and `DROP TABLE|COLUMN|SCHEMA` or `RENAME`
     in the SQL it executes (what is passed to execute() or text(); not a .sql file
     it reads). Only upgrade() is read: downgrade() drops by nature. Note that
     `ALTER TYPE ... RENAME VALUE` / `RENAME TO` (the usual way to change an enum)
     is flagged too, and needs the comment below.

Known limitations: only the body of upgrade() is read, not the helper functions it
calls; the SQL must be written in the call to execute()/text(), not in a variable.
Review those by hand.

A migration that does it on purpose (the contract step, once no deployed version
uses the column) says so with a comment, anywhere in the file:

    # cd: allow-destructive <reason>

Usage: scripts/check_migrations.py [--base origin/master] [versions_dir]

Without --base only the heads are checked. Needs git with --base. Standard library
only. Exit status 0 if all good, 1 if a check fails.
"""

import argparse
import ast
import io
import re
import subprocess  # nosec B404
import sys
import tokenize
from pathlib import Path

DEFAULT_VERSIONS_DIR = (
    Path(__file__).resolve().parent.parent / 'alembic_migration/versions'
)

ALLOW_RE = re.compile(r'#[ \t]*cd:[ \t]*allow-destructive[ \t]+(\S[^\n]*)')
DESTRUCTIVE_CALLS = {'drop_table', 'drop_column', 'rename_table'}
DESTRUCTIVE_SQL = re.compile(
    r'\bDROP\s+(?:TABLE|COLUMN|SCHEMA)\b|\bRENAME\b', re.IGNORECASE
)


def _assigned(tree, name):
    """Return the literal value assigned to `name` at the top of a module."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            # revision: str = 'abc'
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            try:
                return ast.literal_eval(node.value)
            except ValueError:
                return None
    return None


def find_heads(versions_dir):
    """Return the revisions that no other migration comes after."""
    revisions = set()
    parents = set()
    for path in Path(versions_dir).glob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        revision = _assigned(tree, 'revision')
        if not revision:
            continue
        revisions.add(revision)
        down = _assigned(tree, 'down_revision')
        if isinstance(down, str):
            parents.add(down)
        elif down:
            parents.update(down)
    return sorted(revisions - parents)


def _upgrade_nodes(tree):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'upgrade':
            return list(ast.walk(node))
    return []


def _is_sql_call(node):
    # op.execute(...), connection.execute(...), text(...), sa.text(...)
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', None)
    return name in ('execute', 'text')


def find_destructive(source, filename='<migration>'):
    """Return what upgrade() of a migration drops or renames, as a list of texts.

    The SQL is what is passed to `execute()` or `text()`: not the docstrings, nor
    the other strings.
    """
    found = []
    seen = set()
    for node in _upgrade_nodes(ast.parse(source, filename=filename)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name in DESTRUCTIVE_CALLS:
                found.append(f'line {node.lineno}: {name}')
            elif name == 'alter_column' and any(
                k.arg == 'new_column_name' for k in node.keywords
            ):
                found.append(f'line {node.lineno}: alter_column(new_column_name=...)')
        if _is_sql_call(node):
            for part in ast.walk(node):
                if (
                    isinstance(part, ast.Constant)
                    and isinstance(part.value, str)
                    and id(part) not in seen
                ):
                    seen.add(id(part))
                    match = DESTRUCTIVE_SQL.search(part.value)
                    if match:
                        found.append(
                            f'line {part.lineno}: SQL {match.group(0).upper()}'
                        )
    return found


def allow_reason(source):
    """Return the reason given by `# cd: allow-destructive <reason>`, if any.

    Only a real comment counts, not the same text in a string or a docstring.
    """
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    for token in tokens:
        if token.type == tokenize.COMMENT:
            match = ALLOW_RE.match(token.string)
            if match:
                return match.group(1).strip()
    return None


def added_migrations(base, versions_dir):
    """Return the migrations added since the merge base with `base`."""
    versions_dir = Path(versions_dir).resolve()
    top = subprocess.run(  # nosec B603 B607
        ['git', 'rev-parse', '--show-toplevel'],
        cwd=versions_dir,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    out = subprocess.run(  # nosec B603 B607
        ['git', 'diff', '--name-only', '--diff-filter=A', f'{base}...HEAD', '--', '.'],
        cwd=versions_dir,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(Path(top) / line for line in out.splitlines() if line.endswith('.py'))


def check(versions_dir, new_migrations=()):
    """Return the list of the errors."""
    errors = []
    heads = find_heads(versions_dir)
    if len(heads) != 1:
        errors.append(
            f'{len(heads)} alembic heads ({", ".join(heads) or "none"}): '
            'there must be one, add a merge migration (alembic merge heads)'
        )
    for path in new_migrations:
        source = Path(path).read_text(encoding='utf-8')
        destructive = find_destructive(source, str(path))
        if destructive and not allow_reason(source):
            errors.append(
                f'{Path(path).name} drops or renames something the previous version '
                'may still use ('
                + '; '.join(destructive)
                + '). Split it (expand now, contract in a later release), or if it '
                'is the contract step add a comment: # cd: allow-destructive <reason>'
            )
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--base', help='the branch to compare with, e.g. origin/master')
    parser.add_argument('versions_dir', nargs='?', default=DEFAULT_VERSIONS_DIR)
    args = parser.parse_args(argv)

    new = added_migrations(args.base, args.versions_dir) if args.base else []
    errors = check(args.versions_dir, new)
    for error in errors:
        print(f'ERROR: {error}', file=sys.stderr)
    if not errors:
        print(f'Migrations ok ({len(new)} new since {args.base or "-"})')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
