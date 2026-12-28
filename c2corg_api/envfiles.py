"""How the configuration is read from the environment.

Used by `scripts/env_replace`.

`docker/scripts/entrypoint.sh` renders the .ini files from the environment of the
container (what Compose gives it), then `config/env.default` and `.env` for what the
environment does not set (`--keep-env`: the first file wins, so `.env` only
gives the names `config/env.default` does not define).
"""

import os

from dotenv import load_dotenv


def load_env_files(env_files, override=True):
    """Load the env files into `os.environ`, and return the environment.

    With `override=False` (`--keep-env`) the variables already set win, then the
    first file that defines one. A missing file is ignored.
    """
    for path in env_files:
        load_dotenv(path, override=override)
    return dict(os.environ)
