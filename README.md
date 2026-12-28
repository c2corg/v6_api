# [camptocamp.org](https://www.camptocamp.org) API

[![GitHub license](https://img.shields.io/github/license/c2corg/v6_api.svg)](https://github.com/c2corg/v6_api/blob/master/LICENSE)
![Build status](https://github.com/c2corg/v6_api/actions/workflows/ci.yml/badge.svg)
![Github Code scanning](https://github.com/c2corg/v6_api/workflows/Github%20Code%20scanning/badge.svg?branch=master)
[![Codacy Badge](https://app.codacy.com/project/badge/Coverage/323754cf688042688899e6028fdfeff7)](https://app.codacy.com/gh/c2corg/v6_api/dashboard)
[![Known Vulnerabilities](https://snyk.io/test/github/c2corg/v6_api/badge.svg)](https://snyk.io/test/github/c2corg/v6_api)

Using the API: read the [guide to the API](docs/api.md) (authentication, rate limiting, errors...), and browse its
routes at <https://api.camptocamp.org/docs>.

## Architecture

### Backend (v6_api)

[![Backend (v6_api)](docs/architecture/backend.png)](https://c2corg.github.io/v6_api/architecture/backend.html)

### Background jobs and harvesters

[![Background jobs and harvesters](docs/architecture/batch.png)](https://c2corg.github.io/v6_api/architecture/batch.html)

### Local development

[![Local development](docs/architecture/local-dev.png)](https://c2corg.github.io/v6_api/architecture/local-dev.html)

### CI/CD

[![CI/CD](docs/architecture/ci-cd.png)](https://c2corg.github.io/v6_api/architecture/ci-cd.html)


Interactive versions and more: <https://c2corg.github.io/v6_api/>.

## Getting started: Dev Container (recommended)

Python, PostgreSQL/PostGIS, Elasticsearch and Redis all run in the containers defined in
[`.devcontainer/`](.devcontainer/README.md): nothing but a container engine is installed on your
machine. A [manual setup](HOWTO-MANUAL-DEV.md), with Python on the host, also exists but is not
recommended.

### Prerequisites

- Docker (Docker Desktop, or Docker Engine with Compose v2), or Podman (see [Podman](#podman)).
- Optional: [VS Code](https://code.visualstudio.com/) with the
  [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers).

On Apple Silicon, the published database image runs under amd64 emulation (the Python container
and Elasticsearch 9 are native): it works, the first start is just slower.

### With VS Code

1. `git clone https://github.com/c2corg/v6_api && code v6_api`
2. Click **Reopen in Container** (or command palette → `Dev Containers: Reopen in Container`).
3. Wait for `.devcontainer/setup.sh` (the `postCreateCommand`) to finish: a few minutes the first time,
   up to ~10 minutes if the search index has to be rebuilt under emulation.
4. In a VS Code terminal (it runs in the app container): `make serve`, then open
   <http://localhost:6543/health>.

### Without VS Code

The same stack from any terminal. Compose does not run the `postCreateCommand`, so run the setup
yourself. A shell alias keeps the commands short:

```sh
git clone https://github.com/c2corg/v6_api && cd v6_api
alias dc='docker compose -p v6-api-dev -f .devcontainer/docker-compose.yml'   # or podman compose

dc up -d --build --wait                     # build the app image, start and wait for the services
dc exec app bash .devcontainer/setup.sh     # once, and again after a rebuild
dc exec app make serve                      # foreground; then http://localhost:6543/health
dc exec app bash                            # a shell in the app container, for the commands below
dc stop                                     # stop, keeping the data
```

### What `setup.sh` does

It installs the locked Python dependencies (in `/opt/venv`, outside the workspace) and the git
pre-commit hook, generates the `*.ini` files, migrates the dev database to the alembic revision of
your checkout, creates the test database, and builds the search indices (one per document type)
from the dev database, or keeps the ones of the `es_data` volume if they match the indexing code of
your checkout. It is idempotent: re-run it after pulling
or switching branches; it keeps your data.

### Where the commands run

Unless stated otherwise, the `make`, `pytest`, `alembic`… commands of this README run **inside the
app container** (a VS Code terminal, or `dc exec app bash`). Do not run `make bootstrap` or
`make start` there: they belong to the manual setup.

| Service       | Hostname (from the app container) | From the host                                 |
|---------------|-----------------------------------|-----------------------------------------------|
| API           | `localhost:6543`                  | `127.0.0.1:6543` (once `make serve` runs)     |
| PostgreSQL    | `postgresql:5432`                 | forwarded by VS Code only                     |
| Elasticsearch | `elasticsearch:9200`              | forwarded by VS Code only                     |
| Redis         | `redis:6379`                      | forwarded by VS Code only                     |

### Rebuilding and resetting

- Dependencies or `.devcontainer/Dockerfile` changed: `Dev Containers: Rebuild Container` in VS Code,
  or `dc up -d --build --wait` then `dc exec app bash .devcontainer/setup.sh`.
- Fresh database and index (**deletes your local data**): `dc down -v && dc pull`, then start and run
  the setup again. With VS Code the Compose project is named after the folder: find its
  `…_postgres_data` and `…_es_data` volumes with `docker volume ls`.

### Claude Code on the web / restricted sandboxes

See [docs/claude-code-cloud.md](docs/claude-code-cloud.md) (`scripts/sandbox-up.sh`).

Partner outings (skitour.fr, gulliver.it) and their offline demo: [docs/partner-outings.md](docs/partner-outings.md).

### Podman

Use a Compose provider supporting `up --wait` (Docker Compose v2 or podman-compose 1.6+; check with
`podman compose version`, choose one with `PODMAN_COMPOSE_PROVIDER`).

- macOS: `podman machine start` (`podman machine init` first if there is no machine).
- Linux, rootless: `systemctl --user enable --now podman.socket`.
- VS Code: set **Dev Containers: Docker Path** to `podman` and **Dev Containers: Docker Compose
  Path** to your provider, e.g. `podman-compose`.
- Without VS Code: `alias dc='podman compose -p v6-api-dev -f .devcontainer/docker-compose.yml'`.

## Configuration and development data

- Do not edit the generated `*.ini` files. Put your overrides in `config/env.local` (git-ignored)
  and run `make load-env`. In the dev container, `config/env.devcontainer` is applied last, so the
  service hostnames always point to the containers.
- The dev database is a lightweight anonymized extract of production (about 45,000 documents), and
  Elasticsearch comes with its index already built: see
  [`scripts/dev-database`](scripts/dev-database/README.md).
- Accounts: `moderator`, `user`, `blocked`, `unvalidated`, password `c2c` for all.
- The UI dev servers (`npm run serve` in c2c_ui, `http://localhost:8080` or any other port of
  `localhost` / `127.0.0.1`) are allowed by the CORS configuration of the local API: select
  `http://localhost:6543` as their backend.
- There is no Discourse: `config/env.dev` sets `discourse_enabled="false"`. Logging in, registering
  and editing a profile work; creating the comments topic of a document answers 503. To work on the
  forum, run a Discourse and set `discourse_enabled="true"`, `discourse_url`, its key and secret in
  `config/env.local`. The tests mock the forum and do not need it.
- Dependencies: edit `pyproject.toml`, run `uv lock`, commit both files, then re-run the setup.

For the "Mobilité douce" (public transport) features, see [SMART-ORIGIN-README.md](SMART-ORIGIN-README.md).

## Development

### Running the API and the workers

```sh
make serve                 # the API, with auto-reload, on port 6543
make run-syncer            # Elasticsearch syncer: needed to see your edits in the search
make run-background-jobs   # scheduled jobs
```

Each one stays in the foreground: use one terminal per command. Check <http://localhost:6543/health>.
Browse the API documentation (Swagger UI) at <http://localhost:6543/docs>, see [docs/openapi.md](docs/openapi.md). The rules of the API for its clients (authentication, rate limiting, errors, caching...): [docs/api.md](docs/api.md).

### Code layout

The API is a [FastAPI](https://fastapi.tiangolo.com/) application, served by uvicorn: `c2corg_api/asgi.py` reads the `.ini` file named by `C2C_API_CONFIG` (`production.ini` by default). In production, gunicorn runs uvicorn workers (`gunicorn -k uvicorn_worker.UvicornWorker c2corg_api.asgi:app`).

`c2corg_api.config` reads the settings of the `.ini` files, for the application and the scripts. The tests drive the application through a WSGI bridge (`c2corg_api:main`).

- `c2corg_api/app.py`: the FastAPI application, its middlewares (CORS, token validation, unexpected errors) and the answers to unknown routes and methods.
- `c2corg_api/web/`: the routes, one module per resource (`documents.py`, `users.py`, `navitia.py`…). They are thin: each one runs a function of `views/` through `web/handlers.py` (the order of the checks, the commit of the writes); `web/request.py` gives the views the request they expect (`validated`, `errors`, `matchdict`…), `web/checks.py` checks the content type, the permission and the origin, and `web/answers.py` turns what the views return or raise into the answer.
- `c2corg_api/views/`: the view functions and their validators (`views/validation.py`). `@write(...)` in `views/resource.py` declares the validators, permission and content type of a write view; the read routes declare theirs in `web/`. The route checks the rate limiting (writes only), then the content type, the permission and the validators, and calls the view.
- `c2corg_api/schemas/`: the Pydantic schemas of the request bodies; `c2corg_api/models/`: the SQLAlchemy models.
- `c2corg_api/security/`: tokens (`roles.py`), rate limiting, Discourse client; `c2corg_api/httpexceptions.py`: the HTTP errors the views raise.
- `c2corg_api/scripts/`: the Elasticsearch syncer, the job scheduler and the maintenance scripts; they read the `.ini` file with `c2corg_api/config.py`.
- `c2corg_api/harvest/` and `c2corg_api/avalanche_bulletins/`: the scheduler harvests the avalanche bulletins into PostgreSQL, the API reads them from there: see [docs/harvest.md](docs/harvest.md) and the
  [background jobs diagram](https://c2corg.github.io/v6_api/architecture/batch.html).

### Running tests

```sh
make test                                        # pytest -n 4
pytest c2corg_api/tests/models/test_book.py      # one file
```

Without the dev container nor the manual setup, `docker-compose.test.yml` runs them in containers of their own, from any checkout or git worktree (about 2.5 GB of memory):

```sh
docker compose -f docker-compose.test.yml run --rm tests c2corg_api/tests/models/test_book.py  # arguments of pytest
docker compose -f docker-compose.test.yml down -v                                              # when done
```

- With `-n`, each [pytest-xdist](https://pytest-xdist.readthedocs.io/) worker uses its own database (`<test database>_gw0`, `_gw1`...), Elasticsearch index and Redis names, created on the first run. The test database user needs the right to create databases.
- Write new tests as plain functions asking for the fixtures of `c2corg_api/tests/conftest.py` (`client`, `session`, `user_ids`, `tokens`, `settings`...) and the helpers of `c2corg_api.tests` (`auth_headers`, `send_json`...); the shared document scenarios are in `c2corg_api/tests/views/scenarios.py`. See #2610.
- A warning fails the tests (`filterwarnings` in `pyproject.toml`): fix its cause rather than ignoring it. The only exceptions are listed, with their reason, in `filterwarnings`.

#### API contract tests

`c2corg_api/tests/contract/` checks what the clients of the API rely on, so that a change of framework or library cannot change it unnoticed:

- `routes.txt` lists every route with its methods and permission. After adding, removing or changing a route, regenerate it with `python -m c2corg_api.tests.contract.inventory`.
- Each contract test sends a request and compares the status, the headers clients rely on (CORS, `Cache-Control`, `ETag`…) and the shape of the JSON body (keys and value types) with a snapshot in `snapshots/`. After an intended change of the API, rewrite the snapshots with `CONTRACT_UPDATE=1 pytest c2corg_api/tests/contract` and review their diff.
- Every route has a contract test (marked with `@contract(...)`); `pending.txt`, empty, would list a route without one. A new route needs its contract test.

#### Load test

`scripts/loadtest.py` replays a mix of read requests (documents, listings, search, history) with a few threads and prints throughput and latency percentiles per kind of request. It compares two versions of the API on the same machine and data; run each version twice to see the noise:

```sh
python scripts/loadtest.py http://localhost:6543 --threads 8 --duration 60
```

For load tests of a staging environment, use the Locust scenarios in [`c2corg_api/scripts/loadtests/`](c2corg_api/scripts/loadtests/README.md).

### Linting

```sh
make format   # ruff format + ruff check --fix (VS Code also formats on save in the dev container)
make lint     # ruff check + ruff format --check, as in CI
make audit    # known vulnerabilities of the locked dependencies (exceptions: AUDIT_IGNORE in the Makefile)
```

Git hooks run ruff before each commit and refuse commits authored by Claude and generated `claude/...` or
`ccr-...` branch names (`scripts/check-authorship.sh`), at commit and at push. The setup installs them; in an
existing clone, run `pre-commit install` again. They use the Python of the app container: commit from the dev
container (VS Code does), or install `pre-commit` on the host too (`uv tool install pre-commit` or
`brew install pre-commit`) to commit from a host terminal.

### Other

- Flush the Redis cache: `make flush-redis`.
- The indices are named `<elasticsearch_index>_<document type>` (e.g. `c2corg_w` for the waypoints). Their
  settings and mappings are the JSON files of `c2corg_api/search/es_mappings`. To re-create them, run
  `python -m c2corg_api.scripts.es.create_index development.ini` (it deletes the existing ones), then
  `fill_es_index` again. If Elasticsearch has authentication enabled, set `elasticsearch_scheme`,
  `elasticsearch_user` and `elasticsearch_passwd` in `config/env.local`.
- Rebuild all the indices without interrupting the search (production): `reindex_es production.ini`.
  New timestamped indices (`<elasticsearch_index>_<type>_<timestamp>`) are built next to the live ones,
  then the names of the document types (`c2corg_w`...) are switched to them as aliases, atomically.
  The first time, if they are still real indices, run once with `--replace-index` (short search gap).
  `--keep-old` keeps the previous indices instead of deleting them.
- What the indices hold for the text search (mapping version 2):
  - the titles of every language, in three fields (`raw` whole words, `ngram` prefixes, `contentheavy` stemmed). The
    analyzers of the queries expand the synonyms of `c2corg_api/search/synonyms.py` (`st`/`saint`, `mt`/`mont`,
    `aig`/`aiguille`...; the orientations `n`/`nord`/`north`... in the `raw` fields only), the index keeps the
    titles as written. The rules are Elasticsearch synonym sets: once changed, `update_es_synonyms production.ini`
    applies them to the live indices, without a reindex;
  - `context` and `context_kind` of the waypoints, routes, outings, books and maps (`c2corg_api/search/context.py`):
    the titles of their areas, the words of their type and activities (`KIND_WORDS`, in fr, en, it, de, es), the
    author, editor and ISBN of the books, the code and editor of the maps. They are searched only when the strict
    search of several words finds fewer than 5 documents of a type (not one word: every keystroke would search
    twice), never in the strict query;
  - `content_<lang>` of the articles: their summary and description without bbcodes, Markdown links and URLs,
    searched after their title;
  - `popularity` of the waypoints and routes, `1 + 0.02 * log10(1 + number of outings)` (at most 1.05; the outings of
    a waypoint are those of its routes), a factor of the score. The one of a route is refreshed when an outing is
    (un)associated; the one of a waypoint when it is indexed for another reason and by `reindex_es`.
  - Known staleness, until a full reindex: the `context` of a document keeps the old title of an area that was
    renamed; the popularity is refreshed when a route or a waypoint is indexed and by a full reindex, not when an
    outing is deleted.
- Compute again the quality ("complétude") of the outings, after the rules of the UI changed (see
  [c2corg_api/scripts/outings/README.md](c2corg_api/scripts/outings/README.md)): `recompute_outing_quality development.ini --dry-run`.

## Continuous deployment

The image is deployed alone (the infra repository pulls it): it says what it needs, and CI keeps the
migrations compatible with the version still serving.

- `c2corg_api_preflight [--check-es-mapping] [config_uri]`, run in the image before `alembic upgrade head`.
  It lists the environment variables that are missing (`REQUIREMENTS` in `c2corg_api/scripts/preflight.py`:
  the ones whose default in `config/env.default` is wrong in a deployed API, like `jwt_secret_key` or
  `db_password`; they are read from the container environment). Exit status: 0 ok,
  1 variables missing, 2 a check could not run, 3 the indices have no mapping version, 4 their mapping version
  is not the one of the image. `--check-es-mapping` is the last two checks.
- `c2corg_api_smoke [--revision SHA] [base_url]`, run by the infra repository after each instance is
  restarted (in its container, `http://127.0.0.1:8080`): `/health` answers 200 with PostgreSQL, Elasticsearch
  and Redis `ok` (and, with `--revision`, the build of that commit), `/waypoints?limit=1` returns a document,
  `/search` answers 200. Read-only, five requests. Exit status 0 ok, 1 a check failed (listed), 2 usage.
- The mapping of the Elasticsearch indices has a version, `ES_MAPPING_VERSION` in
  `c2corg_api/search/index_meta.py`, written in the `_meta` of the indices when they are created (next to the
  progress of the syncer, `c2corg_last_sync`: both are always written by merging into the existing `_meta`,
  Elasticsearch replaces it entirely otherwise). **Bump it in a PR that changes the mappings in a way that needs
  a reindex** (field added, removed, new type or analyzer), the deployment then stops until `reindex_es` ran.
  `es_mapping_version <config_uri>` shows it; `es_mapping_version <config_uri> --bootstrap` records the version
  of the code in indices that have none (created before), without a reindex (run it while the syncer is
  stopped, or right before the first deployment: it does not lock against the syncer's writes).
- `scripts/check_migrations.py --base origin/master` (CI, job `migrations`): a single alembic head, and no
  drop or rename (`drop_table`, `drop_column`, `rename_table`, `alter_column(new_column_name=...)`, `DROP
  TABLE|COLUMN|SCHEMA` or `RENAME` in the SQL of `upgrade()`) in the migrations added by the PR. The contract
  step of an expand/contract change, once no deployed version uses the column, is allowed by a comment in the
  migration: `# cd: allow-destructive <reason>`. Known limits: only `upgrade()` is read, not the helpers it calls,
  and the SQL must be in the `execute()`/`text()` call, not in a variable. Changing an enum with `ALTER TYPE ... RENAME` is flagged too
  and needs that comment (give the reason: the old value is no longer written).

## Versions

Production and the dev stack run the same versions:

| Component     | Version                                                                                       |
|---------------|-----------------------------------------------------------------------------------------------|
| Python        | 3.15, dependencies managed with uv                                                            |
| Web framework | FastAPI, served by uvicorn                                                                    |
| PostgreSQL    | PostgreSQL 18 + PostGIS 3.6 (dev: image `ghcr.io/c2corg/c2corg-dev-db`, an anonymized extract) |
| Elasticsearch | 9.5 (+ analysis-icu, `docker/Dockerfile.elasticsearch`), the dev index built locally          |
| Redis         | 8.12.2                                                                                        |

The `prod` job of the CI (`.github/workflows/ci.yml`) runs the tests on these versions; bump them together.

**One source for the dev services.** The dev container (`.devcontainer/docker-compose.yml`) and the manual setup
(`docker-compose.yml`) use the same database image, published by
[`scripts/dev-database/publish.sh`](scripts/dev-database/README.md), and the same Elasticsearch 9 image, built from
`docker/Dockerfile.elasticsearch`. There is no prebuilt index: both setups build it from the database
(`make init-elastic`, about 5 minutes) and keep it in their `es_data` volume.

## Useful links

- [Dev Container details (.devcontainer/README.md)](.devcontainer/README.md)
- [Manual setup, not recommended (HOWTO-MANUAL-DEV.md)](HOWTO-MANUAL-DEV.md)
- [Wiki — Development environment](https://github.com/c2corg/v6_api/wiki/Development-environment-on-Linux)
