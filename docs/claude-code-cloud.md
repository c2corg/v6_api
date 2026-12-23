# Dev stack in Claude Code on the web (restricted sandboxes)

The [dev container stack](../README.md#getting-started-dev-container-recommended) runs unchanged in a
Claude Code cloud environment (Docker is available), but two sandbox restrictions need a workaround,
which `.devcontainer/docker-compose.sandbox.yml` provides. The "demo database" is the anonymized dev
database (`ghcr.io/c2corg/c2corg-dev-db`), restored at the first start; its Elasticsearch 9 index is
built from it by `setup.sh` (`make init-elastic`, a minute or two), there is no prebuilt index image.

Only `c2corg/v6_api` and `c2corg/c2c_ui` are needed; the infra repo (`docker_compose`, CD) is not.

Commits are authored by the person behind the session, not by Claude: set `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`,
`GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL` in your own cloud environment (not a shared one). The hooks and the
pull request check refuse commits by `Claude <noreply@anthropic.com>` and generated branch names.

## One command

```bash
git clone https://github.com/c2corg/v6_api && git clone https://github.com/c2corg/c2c_ui
cd v6_api && scripts/sandbox-up.sh
```

It starts the services, runs `setup.sh`, serves the API on <http://localhost:6543> and, if `../c2c_ui`
exists (or `UI_DIR`), the UI on <http://localhost:8080> against it (`C2C_BACKEND=localhost`). Log in
with `moderator` or `user`, password `c2c`. The first run pulls ~2 GB of images and takes several minutes.

## What the sandbox override fixes

| Symptom | Cause | Fix in `docker-compose.sandbox.yml` |
| --- | --- | --- |
| `error setting rlimit type 7: operation not permitted` when starting elasticsearch | the sandbox refuses the raised `nofile` ulimit | `ulimits` reset (Elasticsearch only warns: `discovery.type=single-node` skips the bootstrap checks) |
| `uv`: `invalid peer certificate: UnknownIssuer` in `setup.sh` | the egress proxy re-signs TLS | mounts the CA bundle (`CCR_CA_BUNDLE`, default `/root/.ccr/ca-bundle.crt`) and sets `SSL_CERT_FILE` (and similar variables) |
| building elasticsearch: `elasticsearch-plugin install analysis-icu` fails, exit code 74, `PKIX path building failed` | the egress proxy re-signs TLS, and the JDK of the image does not trust it | passes the same CA bundle to the build as the secret `ca_bundle`, which `docker/Dockerfile.elasticsearch` trusts for the download only (not kept in the image) |

Other containers named `c2c-db` / `c2c-es` may already exist in the environment: they are unrelated
(no published ports); leave them.

## Elasticsearch 9

- The environment's network must allow `docker.elastic.co` and `docker-auth.elastic.co` (the Elasticsearch
  image) and `artifacts.elastic.co` (the plugin): the package managers setting does not cover them.
- An environment setup script which pre-pulls images should pull
  `docker.elastic.co/elasticsearch/elasticsearch:9.5.7` (the base of `docker/Dockerfile.elasticsearch`),
  `ghcr.io/c2corg/c2corg-dev-db:latest` and `docker.io/library/redis:8.12.2`.
- Do not use `ghcr.io/c2corg/c2corg-dev-es` in place of the build: it is no longer published, and its last
  image is Elasticsearch 2.4, which the API's client refuses (`elasticsearch.UnsupportedProductError` in
  `make init-elastic`, `"es": "error"` in `/health`, HTTP 500 on the lists with a `bbox`).
- An `es_data` volume filled by that image cannot be read by Elasticsearch 9: remove only that service and its
  volume (`$DC`: see [Daily commands](#daily-commands)), then run `scripts/sandbox-up.sh` again. It rebuilds the
  image (with its CA bundle fallback), starts the whole stack, and its `setup.sh` builds the index:

  ```bash
  $DC rm -sf elasticsearch && docker volume rm v6-api-dev_es_data
  scripts/sandbox-up.sh
  ```

## The `.env` file

`.env` is tracked in git and loaded by the app container (`env_file`). It holds the Navitia
(public transport) settings; in dev `NAVITIA_API_KEY="test-key"` is a placeholder.

- If `.env` is missing, `docker compose` refuses to start: `git checkout .env`.
- If `NAVITIA_API_KEY` is empty/unset, or the `test-key` placeholder, the API logs a **warning at
  startup**; the "public transport access" features (journeys, nearby stops of new waypoints) do not
  work, which is expected unless you set a real key in `.env` (do not commit it).
- `scripts/sandbox-up.sh` warns if `.env` or the CA bundle is missing.

## Daily commands

```bash
DC="docker compose -p v6-api-dev -f .devcontainer/docker-compose.yml -f .devcontainer/docker-compose.sandbox.yml"
$DC exec app bash        # shell in the app container (tests: pytest, lint: make lint)
$DC stop                 # stop, keeping the data
```

The stack is lost when the cloud container is reclaimed: run `scripts/sandbox-up.sh` again.

## Running the tests

Once the stack is up (`scripts/sandbox-up.sh`), the tests run in the app container, as `make test`
does in CI: `$DC exec app pytest -n 4` (about 8 minutes, 5080 tests). The container's config comes
from `config/env.devcontainer` (`make CONFIG=config/env.devcontainer load-env`, done by `setup.sh`),
which keeps the partner harvesters on. CI generates its config with `config/env.test` instead, which
switches them off, but it points at `localhost` hosts the container does not have. In the sandbox,
`config/env.local` (git-ignored, loaded before `CONFIG`) sets `harvest_partners_enabled="false"`;
then run the `load-env` above again. Without it, `test_scheduled_when_on` fails.

## Python 3.15 and bcrypt

The dev container runs the released Python 3.15 (`python:3.15-slim-trixie`, 3.15.3 at the time of
writing), where `bcrypt` imports as is. The sandbox's host `uv` cannot fetch 3.15.3 (`uv python
install 3.15.3`: "No download found", the proxy refuses `releases.astral.sh`), so a host `.venv`
(not needed for the tests) runs the beta 3.15.0b4 instead. There, the `bcrypt` 5.1.0 wheel
(`cp315-abi3.abi3t`) installs `_bcrypt.abi3t-x86_64-linux-gnu.so`, which that beta does not load:
`ModuleNotFoundError: No module named 'bcrypt._bcrypt'`. Renaming the file fixes the import, once
per install (again after a `uv` step that reinstalls `bcrypt`):

```bash
mv .venv/lib/python3.15/site-packages/bcrypt/_bcrypt.abi3t-*.so \
   .venv/lib/python3.15/site-packages/bcrypt/_bcrypt.abi3t.so
```

## Before committing: the checks CI and Codacy run

CI (`.github/workflows/ci.yml`) and Codacy gate the PR, and a merge to `master` deploys. Run these
on the files you changed before pushing (Python tools via `uv run --frozen`, Bandit via `uvx`):

```bash
uv run --frozen ruff check c2corg_api es_migration scripts
uv run --frozen ruff format --check c2corg_api es_migration scripts
uvx bandit -c bandit.yml <changed .py files>
```

- **Python syntax:** Python 3.15 (`requires-python` in `pyproject.toml`) allows `except A, B:` without
  parentheses (PEP 758), but flake8 and the Codacy analyzers reject it (E999). `ruff format` rewrites a
  parenthesized `except (A, B):` back to the unparenthesized form, so neither spelling passes both tools.
  Use a named tuple instead: `FILE_READ_ERRORS = (OSError, ValueError)` and `except FILE_READ_ERRORS:`.
- **Bandit:** Codacy runs it with `bandit.yml`, which only skips `assert` in tests. Subprocess calls with
  a fixed argv and no shell (B404, B603, B607) and placeholder values in test fixtures (B105) are reported.
  Silence a reviewed finding with `# nosec <code>` on the flagged line, never a bare `# nosec`, and say
  why in the PR description. Do not silence real findings.
- **After merging to `master`:** the `Deployments` workflow does not deploy anything. It waits up to 20
  minutes for preprod to report the new commit, then records the result on the environment page. Check its
  `record` job and each environment's health endpoint, which reports the commit it runs (`/health`):
  `gh api repos/c2corg/v6_api/commits/<sha>/check-runs` and `curl https://api.preprod.camptocamp.org/health`,
  `curl https://api.camptocamp.org/health`. A `record` failure only means the commit was not live when the
  wait ended: it may be live later, or already in production. Trust the health endpoints, not the job.
