"""How the configuration is read from the environment.

Shared by `scripts/env_replace`
and `c2corg_api_preflight`, so that the preflight sees what the rendering sees).

`docker/scripts/entrypoint.sh` renders the .ini files from the environment of the
container (what Compose gives it), then `config/env.default` and `.env` for what the
environment does not set (`--keep-env`). `NAME_FILE=/path` gives `NAME` the content
of the file (Docker secrets), for the names `config/env.default` knows.
"""

import os

from dotenv import dotenv_values, load_dotenv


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
        except OSError, ValueError:
            continue
        if content:
            values[name] = content
    return values


def load_env_files(env_files, override=True):
    """Load the env files into `os.environ`, and return the environment, `*_FILE` read.

    With `override=False` (`--keep-env`) the variables already set win.
    """
    from_files = file_values(os.environ, known_names(env_files))
    for path in env_files:
        load_dotenv(path, override=override)
    return {**os.environ, **from_files}
