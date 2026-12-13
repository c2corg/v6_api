# The API documentation (OpenAPI, Swagger UI)

The API describes its routes in an OpenAPI 3.1 document, generated from the code (`c2corg_api/web/openapi.py`), and
serves two UIs to browse it:

| Path            | What                                                                                      |
| --------------- | ----------------------------------------------------------------------------------------- |
| `/openapi.json` | the OpenAPI document, for client generators and tools                                     |
| `/docs`         | [Swagger UI](https://swagger.io/tools/swagger-ui/): browse the routes and "Try it out"     |
| `/redoc`        | [ReDoc](https://redocly.com/redoc): the same document, as a single readable page           |

The document opens with the [guide to the API](api.md) (`info.description`: `c2corg_api/web/api_guide.md`, package
data, which Swagger UI and ReDoc render as Markdown).

Every route is described, with its path parameters, its body and the authentication it requires. Not every answer has
a schema yet, and the query parameters a write route reads in its view are not described yet (e.g. `allow_orphan` on
`DELETE /associations`, `waypoint_extrapolation` on `POST /routes/update_public_transportation_rating`): issue
[#2878](https://github.com/c2corg/v6_api/issues/2878) tracks the rest.

The body of a write route comes from the schema of its body validator (`body_validator`). A view that checks the rules
of its body itself (e.g. `POST /cooker`, `POST /users/mailinglists`) declares its schema with `@write(body=...)`: the
body is validated against it first (an invalid body answers 422, as a `body_validator`), then the view's validators
check the rest (400). A write without a body (`POST /users/logout`, `DELETE /documents/delete/{id}`,
`POST /documents/deleted/{id}/restore`...) has no `requestBody`; `DELETE /associations` has one.

## Enabling it

Off by default: the three paths answer 404, as any unknown path. Two settings, in `common.ini.in`, filled from the
`config/env.*` files:

| Variable (`config/env.*`) | Setting (`common.ini`)   | Default                     | Meaning                                                                                                                       |
| ------------------------- | ------------------------ | --------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `api_openapi`             | `api.openapi`            | `false` (`true` in env.dev) | serve `/openapi.json`, `/docs` and `/redoc`                                                                                   |
| `api_openapi_server_url`  | `api.openapi.server_url` | empty                       | the public URL of the API, e.g. `https://api.camptocamp.org`: the `servers` of the document, where "Try it out" sends its requests. Empty: the server that serves the page |

The development environment (`config/env.dev`, used by `make load-env` and the dev container) turns it on: run
`make load-env` once after pulling, then `make serve`, and open <http://localhost:6543/docs>. The tests keep it off
(`test.ini.in`); those of the document switch it on themselves (`create_fastapi_app({'api.openapi': 'true'})`).

In a deployment, set `api_openapi=true` (and `api_openapi_server_url`) in the environment of the API container
(`environment:` or `env_file:` of the Compose file, as `c2corg/v6-docker-compose` does). Not in the `.env` read by the
Docker entrypoint: it reads `config/env.default` first and keeps the first value it finds, so a value only in `.env`
does not replace the default.

## Getting the document without running the API

`c2corg_api/scripts/export_openapi.py` writes the document as `GET /openapi.json` serves it (it builds the application
and asks it, in the process), as stable JSON: sorted keys, indented by 2, a final newline. No database,
Elasticsearch or Redis is needed, only the dependencies (`uv sync`):

```sh
uv run --frozen python -m c2corg_api.scripts.export_openapi --server-url https://api.camptocamp.org -o openapi.json
```

- The settings the document reads (its `servers`, the limits of `x-rate-limit`) are those of `common.ini.in` filled
  from `config/env.default`, the values of a deployment that does not change them, not of the environment of the
  shell. `--env-file FILE` (repeatable) reads more env files after it, the last one wins; `--config production.ini`
  reads a rendered `.ini` instead. `--server-url` sets `servers` (`api_openapi_server_url`); without it, the document
  has none, as when the setting is empty. Without `-o`, the document is written to the standard output.
- `TestOpenApiExport` (`c2corg_api/tests/test_openapi.py`) checks that the output is what `/openapi.json` answers with
  the same settings.

CI (the `openapi` job of `.github/workflows/ci.yml`) exports it on every run, with the production URL as `servers`:

- the `openapi.json` artifact of the run holds it (Actions, the run, "Artifacts");
- on a pull request, the job summary shows its diff with the document of the target branch, built from that branch's
  code (the first 2000 lines; the whole diff is the `openapi.diff` artifact), or "No change";
- on master, once the tests pass, the `pages` job publishes it at <https://c2corg.github.io/v6_api/openapi.json>,
  next to the diagrams of `docs/` (the same site). It runs only when GitHub Pages publishes from GitHub Actions
  (Settings → Pages → Source: "GitHub Actions"; the `pages-source` job reads it): while Pages deploys `docs/` from the
  branch, the job is skipped and the document is not published.

## Authentication in Swagger UI

The routes that need a user carry `security: [{jwt: []}]` (a lock in Swagger UI); those of the moderators also
`x-required-role: moderator` and "**Moderator only.**" in their description. Both come from the `permission` of the
route's endpoint, the one listed in `c2corg_api/tests/contract/routes.txt`. A route whose view checks the role itself tells which
one in `required_role` (for the documentation only): the account removals (`/users/removals*`) are `authenticated`
for the route, and open to the moderators of the topoguide or of the forum.

`c2corg_api/tests/test_openapi.py` checks that the `permission` matches the route's own check: a request without a
token to a protected route gets the `403` of its permission check, and a sample request without a token to each public
`GET` (no query parameters) is not refused. It catches a missing or a wrong label, not a refusal that depends on the
data, such as a private profile's feed below. Give a new route that needs a user its `permission` (the write routes
get it from their function's checks, `include_handler_write`).

Some routes are open to everyone and answer more to a user. They stay public in the document:

- `GET /profiles/{id}` and `GET /profile-feed`: a profile that is not public is shown only to users (an anonymous
  client gets `not_authorized` and the name, or `403` for the feed);
- `GET /search`: user profiles are searched only for users;
- `GET /{type}/{id}/{lang}/{version_id}`: a masked version's document is shown only to moderators.

To call them with "Try it out":

1. Call `POST /users/login` (`{"username": "...", "password": "..."}`) and copy the `token` of the answer.
2. Click "Authorize" and paste `JWT token="<token>"`, the whole header value: the scheme is a plain `Authorization`
   header, sent as it is pasted.
3. "Logout" in the same dialog forgets it; reloading the page too.

Without a token, or without the role, the API answers 403; with an unknown or expired token, 401 (on any route).

## Summaries and tags

Every operation has a short `summary` (the line Swagger UI and ReDoc show next to the path) and one tag (the
family it is listed under):

- The **summary** says what the operation does for the client, in the imperative, in one line of 60 characters at
  most, without a final period: `Create a route`, `List the users you follow`, `Tell whether a document is in your
  favourites`. "you", "your" are the authenticated user. The longer explanation goes in the `description`: the
  docstring of a read endpoint, or `description=` of `add_api_route`. Without a summary, FastAPI would show the name
  of the endpoint (`Endpoint` for every write).
- The **tag** is one of the families of `c2corg_api/web/openapi_tags.py`. `TAGS` lists them in the order the pages
  show them, each with a one-sentence description: the top-level `tags` of the document. A new family is added
  there, at its place in the order.

Where they are set, for a new route:

| Route                                              | Summary and tag                                                                               |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| a read (`app.add_api_route`)                       | `summary=` and `tags=[tags.X]` of `add_api_route`, often a column of the module's route table |
| a write (`include_handler_write`)                  | its `tag=` and `summary=` arguments (required), often columns of the module's `WRITES` table  |
| the routes of a document type (`web/documents.py`) | built from the type's names and tag in `TYPES`: `Create a route`, `Get a version of an image` |
| the Navitia routes (`web/navitia.py`)              | `SUMMARIES`, by view function                                                                 |

`c2corg_api/tests/test_openapi.py` (`TestOpenApiSummariesAndTags`) checks it: no operation without a summary (or with
`Endpoint`), the length, the final period and the first word (one of `SUMMARY_VERBS`: add a verb there when a summary
needs a new one), no two operations with the same summary, one tag per operation, every tag used declared with a
description and every declared tag used, and at most `MAX_OPERATIONS_PER_TAG` operations in a tag.

## Response schemas

The answer of a route is described by a Pydantic model of `c2corg_api/web/responses/`, named by the endpoint:
`endpoint.response_schema = DocumentChanges`. `document_responses()` (`web/openapi.py`) adds the schemas of these models,
and of the models they use, to `components.schemas`, under the name of their class.

The models only describe the answers: they are not FastAPI `response_model`s, nothing filters or validates the dicts
the views return. They are written from the view that builds the answer, as it builds it:

- a field with a default (`= None`) is optional: the view may leave the key out. The default is not shown;
- `X | None` is a value that may be `null`;
- the description of a model is its docstring (or `description` in `json_schema_extra`, for one longer than a line),
  that of a field its `Field(description=...)`;
- a model deriving from `Inline` (a small object of an answer: an author, a locale...) has no schema of its own: its
  schema is written where it is used;
- an answer whose keys depend on the document type (`Document`) says so with `extra='allow'`;
- a write that answers an empty object (`{}`: done) has the shared `Empty` model (`web/responses/__init__.py`), which
  allows no key: the updates of the documents, the associations, the follows and blocks...; the `null` of
  `POST /users/validate_change_email/{nonce}` and `POST /routes/update_public_transportation_rating` has the `Null`
  one (`web/responses/users.py`);
- the creation of a document answers its id (`DocumentCreated`, `web/responses/document_writes.py`): the creations
  and updates of every type return what `create_document` and `put_document` (`views/document.py`) build, so
  `include_document_writes` (`web/documents.py`) names their answers for all the types;
- an answer passed through from another service (the journeys and isochrones of Navitia, the CAAML avalanche
  bulletins, the post of Discourse that `POST /forum/topics` creates) describes only what our code adds or relies on,
  the rest is left open (`extra='allow'`, `JsonObject`), with a link to the documentation of the service;
- a list of items of several kinds is a union told apart by a key (`DeletedDocuments`: the deletions and the merges,
  by `kind`), shown as a `oneOf` with its `discriminator`;
- a bare value is a `RootModel` (`WaypointReachability`: a boolean, `Coverage`: a string or `null`,
  `CookedMarkdowns`: an object of any keys);
- an answer that is not JSON has no model but a `RawAnswer` (`web/responses/__init__.py`), set as
  `endpoint.raw_answer`: the media type the view answers and the schema of its body, which replace FastAPI's
  `application/json: {}`. The XML sitemaps are `text/xml` (a `string`), the PDF bulletin `application/pdf`
  (`string`, `binary`), the breached password ranges `text/plain`, the progress of the Navitia jobs
  `text/event-stream` (its events are told in the description). A view that only redirects (the image proxy) has
  its redirect status instead of the 200 (`status=302`, without media type, with the `Location` header);
- other statuses that answer the same body (the 500 and 404 of `GET /health`) are given to `add_api_route` as
  `responses`, referring to the component.

The contract tests (`c2corg_api/tests/contract/schemas.py`) check every JSON answer they get against the response
schema of its route in `/openapi.json`: a model that no longer matches its view fails the tests. The media type of a
2xx answer must be one its operation declares (a `RawAnswer`, or `application/json`). The check is stricter
than the document: an object may not hold keys its schema does not list, unless the schema allows them
(`additionalProperties`). A key added to an answer is added to its model too.

`MAX_UNTYPED_RESPONSES` (`c2corg_api/tests/test_openapi.py`) counts the operations still without a response schema: it
may only go down. An operation counts as typed when a 2xx answer has a schema, of any media type, or, when it only
redirects, when its 3xx answer has a `Location` header.

## Examples

The main request bodies and query parameters carry examples, which Swagger UI puts in "Try it out" (a list to choose
from when there are several) and ReDoc shows next to the schemas. They live in `c2corg_api/web/examples.py` and tell
one story on camptocamp.org data: an account, a summit (the Mont Blanc du Tacul), a route on it, an outing of that
route, an image, an article, a book, an incident report; the listings search around Chamonix (`bbox` in EPSG:3857, the
Mont-Blanc range `a=14410`). No real account: the password and the captcha are placeholders.

- A body example is an OpenAPI `examples` map (`{name: {summary, description, value}}`), added to the
  `application/json` content of the `requestBody` by `request_bodies()` (`web/openapi.py`) from the `body_examples`
  of the route's endpoint. `include_handler_write` takes it from the `body_examples` of the handler (set next to its
  `response_schema`: `login_user.body_examples = examples.LOGIN`), or from its `body_examples` argument:
  `include_document_writes` gives the creation (`document_creation(prefix)`) and the update (`document_update(prefix)`)
  of the waypoints, routes, outings, images, articles, books and incident reports. The update shows the document sent
  back whole with the `version` it was read at, and those of its locales and geometry, and a `message`.
- A query parameter example is the `openapi_examples` of its `Query` (`query_examples(name, prefix)`: `q`, `pl`,
  `bbox`, `limit`, `offset`, `t`), or, for the search filters (`web/search_parameters.py`), the `examples` of
  `filter_examples(doc_type, name)` (`FILTERS`: `act`, `a`, `wtyp`, `date`). Swagger UI fills every parameter with its
  first example: the examples of a listing make sense together (a word of the titles of the documents in the box), and
  `bbox` has none on the listings of documents without a place (articles, books).

To add one, write it in `web/examples.py` and attach it as above. `c2corg_api/tests/test_openapi_examples.py` checks
every example of the document against the schema of its body or parameter, with the validator and the format checks
of the contract tests (`closed`: a key the schema does not list fails); it sends the body examples to the API in the order of the story, as a user and
with the ids of the documents it creates, and the query examples of each listing together, and expects them to be
accepted. It also lists the operations that must keep their examples (`BODIES`, `PARAMETERS`).

## Rate limits

The operations the API rate-limits (`c2corg_api/security/rate_limiting.py`) declare a `429` (the reusable
`components.responses.TooManyRequests`, with the `Errors` body and `Retry-After`) and an `x-rate-limit` extension: a
list of the buckets the request is counted in, e.g. for `POST /users/login`:

```json
"x-rate-limit": [
  {"bucket": "login", "key": "ip", "limit": 20, "window": 900, "description": "…",
   "settings": ["rate_limiting.anonymous_limit", "rate_limiting.anonymous_window_span", "rate_limiting.window_span"]},
  {"bucket": "login_failures", "key": "account", "limit": 10, "window": 900, "description": "…",
   "settings": ["rate_limiting.login_failures_limit", "rate_limiting.login_failures_window_span"]},
  {"bucket": "write", "key": "user", "limit": {"user": 50, "moderator": 100, "robot": 1000}, "window": 900,
   "description": "…", "settings": ["rate_limiting.limit", "rate_limiting.limit_moderator", "rate_limiting.limit_robot",
   "rate_limiting.window_span"]}
]
```

- `limit` and `window` (seconds) are read from the settings when the document is generated: those of the
  deployment. `settings` names them (the first window setting that is set wins).
- The buckets and their settings are in `BUCKETS` (`security/rate_limiting.py`), which the limiters read too.
- Which operation counts in which bucket comes from the code: every write served by `include_handler_write`
  (`write_rate_limits`: the write quota, or the favourites one, plus the per-IP buckets of `/users/login` and
  `/users/request_password_change`), and the views or endpoints marked `@rate_limited(...)` (the failed logins, the
  password reset emails, the public transport searches, the breached password ranges).
- The public transport searches that call Navitia in the request also declare the `503` of its daily budget, with
  `Retry-After` (`navitia_budget` on the view, `views/navitia.py`).
- The proxy in front of the API can answer `429` on any route: not repeated on each operation, the guide and the
  `TooManyRequests` response describe it.

`c2corg_api/tests/test_openapi.py` (`TestOpenApiRateLimits`) checks it: a function that calls a limiter of
`security/rate_limiting.py` must carry `@rate_limited` (or have an enclosing function that does), every write declares
the `429`, a public `GET` answers `429` (every limit by address reached) only if it declares it, and the Navitia routes
answering the `503` of the budget are those declaring it.

## Notes

- Swagger UI and ReDoc load their JavaScript and CSS from `cdn.jsdelivr.net` (FastAPI's defaults): the browser needs
  to reach it. The API sends no `Content-Security-Policy`; a proxy in front of it that adds one must allow that host
  for these pages.
- `/docs`, `/redoc` and `/openapi.json` are public, and go through the same middlewares as every route: a request with
  an invalid `Authorization` header gets the usual 401, CORS headers are added for the allowed origins. Browsers send
  no `Authorization` header to fetch these pages; Swagger UI sends one only on the requests of "Try it out", once
  authorized.
- Browsers send an `Origin` header on the writes of "Try it out" (POST, PUT, DELETE), even to the server of the page,
  and the API answers a 400 to an origin it does not allow. With the documentation on, the origin of
  `api_openapi_server_url` (e.g. `https://api.camptocamp.org`) is allowed too: only the pages of the API itself have
  it. There is no need to add it to `cors_allowed_origins`.
- `/openapi.json` is answered with `Cache-Control: public, max-age=300`: no cache stands in front of the API.
- `info.version` is the version of the package (`version` in `pyproject.toml`), or the commit (`cache_version`) when the package is not installed.
