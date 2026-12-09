# The guide to the API

The rules every route of the API follows: base URL, authentication, rate limiting, refused requests, timeouts,
errors, editing documents, languages, pagination, caching, CORS, search filters and stability.

**Read it in [`c2corg_api/web/api_guide.md`](../c2corg_api/web/api_guide.md)**, or at the top of the API
documentation: [Swagger UI](https://api.camptocamp.org/docs), [ReDoc](https://api.camptocamp.org/redoc).

It lives in the package, not here: it is also the description of the OpenAPI document (`info.description`, see
[`openapi.md`](openapi.md)), read by the API at run time, and the Docker image installs the package without `docs/`.
Edit it there; keep its links absolute (it is shown at `api.camptocamp.org/docs`).
