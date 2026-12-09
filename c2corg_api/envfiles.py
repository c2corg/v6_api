"""How the configuration is read from the environment.

Shared by `scripts/env_replace`
and `c2corg_api_preflight`, so that the preflight sees what the rendering sees).

`docker/scripts/entrypoint.sh` renders the .ini files from the environment of the
container (what Compose gives it), then `config/env.default` and `.env` for what the
environment does not set (`--keep-env`: the first file wins, so `.env` only
gives the names `config/env.default` does not define). `NAME_FILE=/path` gives
`NAME` the content of the file (Docker secrets), for the names of
`config/env.default`.
"""

import io
import os
import re
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

# Read errors tolerated for a secret file: a missing or unreadable one is skipped.
FILE_READ_ERRORS = (OSError, ValueError)


def known_names(env_files):
    """Return the names defined by the env files (the ones that can be configured)."""
    return {name for path in env_files for name in dotenv_values(path)}


def file_values(environ, known):
    """Return `{NAME: content of $NAME_FILE}`, for the NAME of `known` not set.

    Only the names the configuration knows: not an ambient `SSL_CERT_FILE`. An
    unreadable or empty file gives nothing (the preflight reports it).
    """
    values = {}
    for key, path in environ.items():
        name = key[: -len('_FILE')]
        if not key.endswith('_FILE') or not path or name not in known:
            continue
        if environ.get(name):
            continue
        try:
            with open(path, encoding='utf-8') as f:
                content = f.read().strip()
        except FILE_READ_ERRORS:
            continue
        if content:
            values[name] = content
    return values


def resolved_files(env_files, environ):
    """Return `file_values` of the environment and of the `*_FILE` of the env files.

    As for the other variables, the environment wins, then the first env file.
    """
    names = {}
    for path in env_files:
        for key, value in dotenv_values(path).items():
            if key.endswith('_FILE') and value:
                names.setdefault(key, value)
    return file_values({**names, **environ}, known_names(env_files))


def _without(path, names):
    """Return the content of an env file, without the (one line) `names` it sets."""
    pattern = re.compile(r'\s*(?:export\s+)?(\w+)\s*=')
    lines = []
    if not Path(path).is_file():
        return io.StringIO('')
    for line in Path(path).read_text(encoding='utf-8').splitlines(keepends=True):
        match = pattern.match(line)
        if not (match and match.group(1) in names):
            lines.append(line)
    return io.StringIO(''.join(lines))


def load_env_files(env_files, override=True):
    """Load the env files into `os.environ`, and return the environment.

    The `*_FILE` are resolved first, so that the defaults that depend on a variable
    (`ui_url`...) are expanded with the value of the file. With `override=False`
    (`--keep-env`) the variables already set win.
    """
    from_files = resolved_files(env_files, os.environ)
    os.environ.update(from_files)
    for path in env_files:
        # without the lines of the variables read from files: even with
        # `override`, the defaults that use them (`${ui_url}`) are expanded with
        # the value of the file, not the one of the env file
        load_dotenv(stream=_without(path, from_files), override=override)
    return dict(os.environ)
