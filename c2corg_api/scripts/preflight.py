#!/usr/bin/env python
"""Checks that an image can be deployed, before the migration and the restart.

Usage: c2corg_api_preflight [--check-es-mapping] [config_uri]

Checks that the environment variables the configuration needs are set (see
REQUIREMENTS), then, with `--check-es-mapping`, that the live ElasticSearch indices
have the mapping version of the code (search/index_meta.py). `config_uri` defaults
to `$C2C_API_CONFIG`, else `production.ini` (rendered by docker/scripts/entrypoint.sh).

Exit status:
  0  all good
  1  environment variables missing (listed)
  2  usage, or a check could not run (the configuration, ElasticSearch unreachable)
  3  the live indices have no mapping version (`es_mapping_version --bootstrap`)
  4  the live indices have another mapping version than the code (reindex needed,
     or an image older than the indices)
"""

import logging
import os
import sys
from collections import namedtuple
from pathlib import Path

from c2corg_api.envfiles import resolved_files

EXIT_OK = 0
EXIT_MISSING_ENV = 1
EXIT_ERROR = 2
EXIT_NO_MAPPING_VERSION = 3
EXIT_MAPPING_VERSION_DIFFERS = 4

Requirement = namedtuple('Requirement', 'name reason unless')

# The settings are rendered into the .ini files by scripts/env_replace from the
# environment (and `.env`), with config/env.default under it; the CORS origins
# default from `ui_url`, which is why they are not listed. Each variable below has there
# a default which is wrong in a deployed API (localhost, `test`, `CHANGE_ME...`):
# keeping it would start an API that cannot work, or one with a known secret.
# `unless=(name, values)`: not required when the variable `name` has one of `values`.
REQUIREMENTS = (
    Requirement('db_host', 'PostgreSQL host (default: localhost)', None),
    Requirement('db_user', 'PostgreSQL user', None),
    Requirement('db_password', 'PostgreSQL password (default: a test one)', None),
    Requirement('db_name', 'PostgreSQL database', None),
    Requirement('elasticsearch_host', 'ElasticSearch host (default: localhost)', None),
    Requirement('redis_url', 'Redis queue and cache (default: localhost)', None),
    Requirement(
        'jwt_secret_key', 'signing key of the tokens (default: CHANGE_ME)', None
    ),
    Requirement(
        'image_backend_secret_key',
        'secret shared with the image service (default: test)',
        None,
    ),
    Requirement('ui_url', 'URL of the UI, in the emails (default: the demo)', None),
    Requirement(
        'recaptcha_secret_key',
        'reCAPTCHA secret (default: a development one)',
        ('skip_captcha_validation', ('true', '1', 'yes', 'on')),
    ),
    Requirement(
        'discourse_sso_secret',
        'secret shared with the forum (default: CHANGE_ME)',
        ('discourse_enabled', ('false', '0', 'no', 'off')),
    ),
    Requirement(
        'discourse_api_key',
        'API key of the forum (default: SET_API_KEY)',
        ('discourse_enabled', ('false', '0', 'no', 'off')),
    ),
)

# the placeholders of config/env.default that nobody replaced
PLACEHOLDERS = ('CHANGE_ME', 'SET_API_KEY')


def read_variable(name, environ=None):
    """Return `(value, problem)` of a variable: `$NAME`, else the file `$NAME_FILE`.

    The `*_FILE` form is the one of Docker secrets (`/run/secrets/...`), also read
    by scripts/env_replace (c2corg_api/envfiles.py). The value is None when it is
    not set, with the problem if there is one to say (the file cannot be read,
    is empty).
    """
    environ = os.environ if environ is None else environ
    value = environ.get(name)
    if value:
        return value, None
    path = environ.get(f'{name}_FILE')
    if not path:
        return None, None
    try:
        value = Path(path).read_text(encoding='utf-8').strip()
    except OSError as e:
        # not the path: it is the one of a secret
        return None, f'{name}_FILE cannot be read ({type(e).__name__})'
    return (value or None), (None if value else f'{name}_FILE is empty')


def check_environment(environ=None):
    """Return the list of the problems of the environment (empty if all is set)."""
    environ = os.environ if environ is None else environ
    problems = []
    for requirement in REQUIREMENTS:
        if requirement.unless:
            other, values = requirement.unless
            if (read_variable(other, environ)[0] or '').lower() in values:
                continue
        value, problem = read_variable(requirement.name, environ)
        if problem:
            problems.append(f'{requirement.name}: {problem}')
        elif value is None:
            problems.append(f'{requirement.name}: not set, {requirement.reason}')
        elif value.startswith(PLACEHOLDERS):
            problems.append(f'{requirement.name}: still a placeholder')
    return problems


def check_es_mapping(config_uri):
    """Compare the mapping version of the live indices with the code's.

    Returns `(exit status, message)`.
    """
    from c2corg_api.config import get_appsettings
    from c2corg_api.search import configure_es_from_config
    from c2corg_api.search.index_meta import ES_MAPPING_VERSION, get_mapping_versions

    logging.getLogger('elasticsearch').setLevel(logging.ERROR)
    try:
        configure_es_from_config(get_appsettings(config_uri))
        versions = get_mapping_versions()
    except Exception as e:
        return EXIT_ERROR, f'ElasticSearch mapping version not checked: {e!r}'
    if not versions or None in versions.values():
        return (
            EXIT_NO_MAPPING_VERSION,
            'The ElasticSearch indices have no mapping version (or do not exist): '
            'run es_mapping_version --bootstrap if their mapping is the one of '
            f'this image (version {ES_MAPPING_VERSION})',
        )
    if set(versions.values()) != {ES_MAPPING_VERSION}:
        found = ', '.join(f'{name}: {v}' for name, v in sorted(versions.items()))
        return (
            EXIT_MAPPING_VERSION_DIFFERS,
            f'ElasticSearch mapping version: the indices have {found}, this image '
            f'needs {ES_MAPPING_VERSION} everywhere: a reindex (reindex_es) is '
            'needed first',
        )
    return EXIT_OK, f'ElasticSearch mapping version {ES_MAPPING_VERSION}: ok'


def main(argv=sys.argv):
    flags = {arg for arg in argv[1:] if arg.startswith('--')}
    args = [arg for arg in argv[1:] if not arg.startswith('--')]
    if not flags <= {'--check-es-mapping'} or len(args) > 1:
        print(__doc__, file=sys.stderr)
        sys.exit(EXIT_ERROR)
    config_uri = args[0] if args else os.environ.get('C2C_API_CONFIG', 'production.ini')

    # what scripts/env_replace renders (entrypoint.sh: config/env.default, then .env,
    # --keep-env): the container's environment wins, else config/env.default, which
    # is what is being checked. `.env` comes after it, so it cannot give these
    # variables: only the environment and the *_FILE count.
    environ = {
        **os.environ,
        **resolved_files(['config/env.default', '.env'], os.environ),
    }
    problems = check_environment(environ)
    if problems:
        print('Preflight FAILED, the environment is incomplete:', file=sys.stderr)
        for problem in problems:
            print(f'  - {problem}', file=sys.stderr)
        sys.exit(EXIT_MISSING_ENV)
    print('Environment: ok')

    if '--check-es-mapping' in flags:
        status, message = check_es_mapping(config_uri)
        print(message, file=sys.stdout if status == EXIT_OK else sys.stderr)
        sys.exit(status)


if __name__ == '__main__':
    main()
