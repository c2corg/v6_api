"""Write the OpenAPI document of the API, as `GET /openapi.json` serves it.

Usage:
  python -m c2corg_api.scripts.export_openapi [--server-url URL]
      [--env-file FILE]... [--config INI] [--output FILE]

Builds the application and asks it for `/openapi.json`, in the process: no
server, database, Elasticsearch or Redis is needed, only the settings the
document reads (its `servers`, the limits of `x-rate-limit`). They are those of
`common.ini.in` filled from `config/env.default` (what a deployment has unless
its environment says otherwise), then from the `--env-file`s (the last one
wins), as `scripts/env_replace` renders them; or those of a rendered `.ini`
(`--config production.ini`). `--server-url` sets `api.openapi.server_url`.

The JSON is written with sorted keys and indented, so that two documents can be
compared line by line (CI publishes it, and shows what a pull request changes:
docs/openapi.md). The document is always on: `api.openapi` is set to `true`.

Exit status: 0 written, 2 usage.
"""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient

from c2corg_api.config import get_appsettings

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / 'common.ini.in'
DEFAULT_ENV = ROOT / 'config' / 'env.default'


# `${name}` or `${name:-default}`, as python-dotenv expands them
_REFERENCE = re.compile(r'\$\{(?P<name>[^}:]*)(?::-(?P<default>[^}]*))?\}')


def expand(value, env):
    """Return `value` with its `${name}` replaced by their value in `env`."""
    return _REFERENCE.sub(
        lambda m: env.get(m['name']) or m['default'] or '',
        value,
    )


def default_settings(env_files=()):
    """Return the settings of `common.ini.in`, filled from the env files."""
    # as scripts/env_replace renders it (without the environment of the
    # process: the document must not depend on where it is written). The
    # `version` of env.default is a Makefile expression (the commit): left
    # empty, the document takes the version of the package (web.openapi)
    env = {}
    for path in (DEFAULT_ENV, *env_files):
        # `${name}` is expanded as the files are read, from the values read
        # before it (as load_dotenv into the environment of env_replace), but
        # never from the environment of the process
        for key, value in dotenv_values(path, interpolate=False).items():
            env[key] = expand(value or '', env)
    env['version'] = ''
    rendered = TEMPLATE.read_text('utf-8').format(**env)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'common.ini'
        path.write_text(rendered, 'utf-8')
        return get_appsettings(str(path))


def document(settings):
    """Return the OpenAPI document the API serves with these settings."""
    # imported here: building the routes imports the views, slow and noisy
    # for `--help`
    from c2corg_api.app import create_fastapi_app

    app = create_fastapi_app({**settings, 'api.openapi': 'true'})
    response = TestClient(app).get('/openapi.json')
    response.raise_for_status()
    return response.json()


def dumps(doc):
    """Return the document as stable JSON: sorted keys, indented, a final newline."""
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog='python -m c2corg_api.scripts.export_openapi',
        description='Write the OpenAPI document of the API (/openapi.json).',
    )
    parser.add_argument(
        '--server-url',
        help='the public URL of the API, the `servers` of the document '
        '(api.openapi.server_url), e.g. https://api.camptocamp.org',
    )
    parser.add_argument(
        '--env-file',
        action='append',
        default=[],
        type=Path,
        help='an env file read after config/env.default (repeatable, the last '
        'one wins)',
    )
    parser.add_argument(
        '--config',
        type=Path,
        help='a rendered .ini file (e.g. production.ini) to read the settings '
        'from, instead of config/env.default and the env files',
    )
    parser.add_argument(
        '--output',
        '-o',
        type=Path,
        help='the file to write (default: the standard output)',
    )
    args = parser.parse_args(argv)
    if args.config and args.env_file:
        parser.error('--config and --env-file are exclusive')
    # a missing file would give no settings, and a document of the defaults
    for path in (*args.env_file, *([args.config] if args.config else [])):
        if not path.is_file():
            parser.error(f'{path}: no such file')
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.config:
        settings = get_appsettings(str(args.config))
    else:
        settings = default_settings(args.env_file)
    if args.server_url is not None:
        settings['api.openapi.server_url'] = args.server_url
    text = dumps(document(settings))
    if args.output:
        args.output.write_text(text, 'utf-8')
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
