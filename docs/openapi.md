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
- an answer whose keys depend on the document type (`Document`) says so with `extra='allow'`.

The contract tests (`c2corg_api/tests/contract/schemas.py`) check every JSON answer they get against the response
schema of its route in `/openapi.json`: a model that no longer matches its view fails the tests. The check is stricter
than the document: an object may not hold keys its schema does not list, unless the schema allows them
(`additionalProperties`). A key added to an answer is added to its model too.

`MAX_UNTYPED_RESPONSES` (`c2corg_api/tests/test_openapi.py`) counts the operations still without a response schema: it
may only go down.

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
