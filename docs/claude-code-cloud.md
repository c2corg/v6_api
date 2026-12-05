# Dev stack in Claude Code on the web (restricted sandboxes)

The [dev container stack](../README.md#getting-started-dev-container-recommended) runs unchanged in a
Claude Code cloud environment (Docker is available), but two sandbox restrictions need a workaround,
which `.devcontainer/docker-compose.sandbox.yml` provides. The "demo database" is the anonymized dev
database (`ghcr.io/c2corg/c2corg-dev-db`), restored at the first start; its Elasticsearch 8 index is
built from it by `setup.sh` (`make init-elastic`, a minute or two), there is no prebuilt index image.

Only `c2corg/v6_api` and `c2corg/c2c_ui` are needed; the infra repo (`docker_compose`, CD) is not.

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

## Elasticsearch 8

- The environment's network must allow `docker.elastic.co` and `docker-auth.elastic.co` (the Elasticsearch
  image) and `artifacts.elastic.co` (the plugin): the package managers setting does not cover them.
- An environment setup script which pre-pulls images should pull
  `docker.elastic.co/elasticsearch/elasticsearch:8.19.18` (the base of `docker/Dockerfile.elasticsearch`),
  `ghcr.io/c2corg/c2corg-dev-db:latest` and `docker.io/library/redis:8.6`.
- Do not use `ghcr.io/c2corg/c2corg-dev-es` in place of the build: it is no longer published, and its last
  image is Elasticsearch 2.4, which the API's client refuses (`elasticsearch.UnsupportedProductError` in
  `make init-elastic`, `"es": "error"` in `/health`, HTTP 500 on the lists with a `bbox`).
- An `es_data` volume filled by that image cannot be read by Elasticsearch 8: recreate only that service and
  its volume, then build the index (`$DC`: see [Daily commands](#daily-commands)):

  ```bash
  $DC rm -sf elasticsearch && docker volume rm v6-api-dev_es_data
  $DC up -d --build --no-deps --wait elasticsearch
  $DC exec app bash -lc 'cd /workspace && make ES_INDEX_URL=http://elasticsearch:9200/c2corg init-elastic'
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
