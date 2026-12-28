#!/bin/bash
# Entrypoint of the `tests` service of docker-compose.test.yml: runs pytest with the given arguments.
set -euo pipefail

# On a copy of the checkout, kept in a volume: the config files generated below do not overwrite those of the
# developer, and only the files changed since the last run are read through the bind mount (reading them all takes
# minutes on a slow disk with Windows). Without .git (in a worktree, it points to a path of the host), nor the
# database dumps.
rsync --archive --delete \
  --exclude=/.git --exclude=/.venv --exclude=/venv --exclude=/.build --exclude=/.claude \
  --exclude=/scripts/anonymize-database --exclude=/c2corg_api/tests/contract \
  --exclude='/*.ini' --exclude=__pycache__ --exclude='*.egg-info' --exclude='*.dump' \
  /src/ /workspace/
cd /workspace

uv sync --frozen --quiet
export PATH=/opt/venv/bin:$PATH

# the same files as in the CI (`make CONFIG=config/env.test load-env`), then the host names of the services
for template in common.ini test.ini alembic.ini; do
  python scripts/env_replace config/env.default config/env.dev config/env.test config/env.devcontainer < "$template.in" > "$template"
done

exec pytest -p no:cacheprovider "$@"
