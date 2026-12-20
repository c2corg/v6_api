# The camptocamp.org API

The rules every route follows: authentication, rate limits, errors, caching, pagination... The routes themselves
are in the [OpenAPI document](https://api.camptocamp.org/openapi.json), browsed with
[Swagger UI](https://api.camptocamp.org/docs) or [ReDoc](https://api.camptocamp.org/redoc). This guide heads both.

## Overview

- **Base URL**: `https://api.camptocamp.org`, with no path prefix (`https://api.camptocamp.org/routes/56789`). For
  tests, the preproduction: `https://api.preprod.camptocamp.org`, with its own accounts and data.
- **HTTPS only**: HTTP is redirected (301), TLS 1.2 or later.
- **JSON** in and out (`Content-Type: application/json` on the bodies sent), except a few routes (sitemaps in XML,
  avalanche bulletins in PDF, images). Answers are compressed (gzip or deflate) when the request sends
  `Accept-Encoding`.
- **Documents**: each type has its routes, and a letter in the answers (`type`):

  | Path          | Type | Path         | Type |
  | ------------- | ---- | ------------ | ---- |
  | `/waypoints`  | `w`  | `/articles`  | `c`  |
  | `/routes`     | `r`  | `/books`     | `b`  |
  | `/outings`    | `o`  | `/areas`     | `a`  |
  | `/images`     | `i`  | `/maps`      | `m`  |
  | `/xreports`   | `x`  | `/profiles`  | `u`  |

  `GET /{path}` lists them, `GET /{path}/{id}` reads one, `POST /{path}` creates one (not for `profiles`: a profile is created with its account, at
   registration), `PUT /{path}/{id}` changes it.
- **Licence of the content**: given in each document read (`license`). The collaborative documents (waypoints,
  routes, books, areas, collaborative articles and images) are under
  [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/), the personal ones (outings, profiles, incident
  reports, personal articles and images) under [CC BY-NC-ND 3.0](https://creativecommons.org/licenses/by-nc-nd/3.0/);
  some images are copyrighted. `license.attribution_url` is the history page of the document, which lists its
  authors: link it where you reuse the content.

## Terms of use

Camptocamp.org is run by a non-profit association of volunteers. An application or a service built on the API
(a web site, a mobile application, a tool of a company...) must first ask the association: see
[how to use the camptocamp.org API](https://www.camptocamp.org/articles/1975413), which tells how to ask. Access is
given on these conditions:

1. **Licences and terms of service**: follow the [terms of service](https://www.camptocamp.org/articles/106731) of
   camptocamp.org and the [licence](https://www.camptocamp.org/articles/106728) of each document (see Overview
   above): [CC BY-SA](https://creativecommons.org/licenses/by-sa/3.0/) (attribution, share alike) or [CC BY-NC-ND](https://creativecommons.org/licenses/by-nc-nd/3.0/) (attribution,
   non commercial, no derivatives). The outings and the other documents under CC BY-NC-ND **cannot be reused in a
   commercial or freemium application** without a specific agreement. Credit the authors, the images and
   camptocamp.org as the licence asks.
2. **Annual membership**: to help cover the costs of the infrastructure, a company joins the Camptocamp
   association every year, as a legal person, on
   [HelloAsso](https://www.helloasso.com/associations/camptocamp-association), for as long as its service runs.
3. **"Edit on camptocamp.org"**: each document shown carries a button or link to the edit page of that document on
   camptocamp.org (`https://www.camptocamp.org/{path}/edit/{id}/{lang}`, e.g.
   `https://www.camptocamp.org/routes/edit/56789/fr`), so that its users help improve the collaborative guidebook.
4. **Identify your application**: send a `User-Agent` or a `Referer` that names the application and how to reach
   you (see below), so that the association can contact you in case of a problem or a peak of traffic.
5. **Calls from a browser**: give the association the origins of your site, to be allowed by CORS (see CORS below).
6. **Reasonable use**: stay within the rate limits (see Rate limiting below).
7. **Changes**: the association pays for the infrastructure, and may change these conditions.

A non-commercial and collaborative project? The association already works with community projects, such as
[YETI](https://www.camptocamp.org/yeti) (snow safety) and SERAC (accidents and incidents): get in touch to
explore a cooperation.

## Identify your client (`User-Agent`)

Bots, scripts, crawlers, mobile applications, servers and any other program calling the API must send a
`User-Agent` of their own, as the HTTP standard recommends
([RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#name-user-agent)): the name and version of the application and a
way to reach its authors (a URL or an email address). For example:

```http
User-Agent: my-topo-app/2.1 (+https://example.org/my-topo-app; contact@example.org)
```

- Do not send the default `User-Agent` of your HTTP library (`python-requests/…`, `curl/…`, `okhttp/…`…), nor copy
  the one of a browser: a desktop browser `User-Agent` sent without the headers a real browser sends is refused
  (`403`, see Refused requests below), and anonymous clients are the first ones to be limited or blocked.
- A named client can be told about a problem rather than blocked.
- Code that runs in a browser cannot set `User-Agent`: the browser sends its own, and the `Referer` of your site
  identifies it (do not hide it with a `Referrer-Policy` of `no-referrer`; see also CORS below).

## Authentication

Reading is open to all: no account is needed, except for a few routes (the list of the profiles, the user's own
data, the moderation). Writing needs an account.

1. `POST /users/login` with `{"username": "…", "password": "…"}` (the username or the email). The answer holds a
   `token` and its `expire` time (Unix seconds). `"remember": false` gives a token of 1 day instead of 14. A user
   who has not accepted the terms of service yet gets `403` until the login sends `"accept_tos": true`.
2. Send it on each request: `Authorization: JWT token="<token>"`.
3. `POST /users/renew`, more than a minute before `expire`, gives a new token for the same lifetime; past that,
   log in again. The former token still works for a minute, for the requests already sent; it cannot be renewed
   twice. A session lasts 90 days at most from the login (365 days for a login sent with `"installed": true`, the
   installed application), renewals included: then log in again.
4. `POST /users/logout` revokes the token. `GET /users/token` tells whether a token is still valid, and its expiry.

A token that is unknown, expired or revoked is refused (`401 Invalid token`) **on every route, public ones
included**: drop it and retry without, or log in again. A blocked account gets `403`. A route that needs an account
answers `403 Authentication required` without a token, `403 Moderator role required` without the role.

## Rate limiting

Keep the use reasonable, for the stability of the service. Today the limit is about **100 requests in 10 s per IP
address or application**; writes (`POST`, `PUT`, `DELETE`) are counted per account, and a few sensitive routes
(login, password reset, public transport searches...) have stricter limits of their own. These limits **may change
at any time, without notice**: do not build on their exact values.

- Over a limit, the answer is `429 Too Many Requests`, with the usual error body and a `Retry-After` header (the
  seconds to wait). It can come on any route.
- The operations the API itself limits declare their `429`, and their current limits in `x-rate-limit`.
- An account that keeps going over its write quota can be **blocked**.

What to do:

- On `429`, wait `Retry-After` seconds before retrying, and slow down.
- Cache what you read (see Caching below), and send a `User-Agent` that names your application and how to
  reach you (see Identify your client above).
- For heavy automated editing, or a higher volume, ask the association.

## Refused requests

The proxy answers some requests `403`, with an HTML page rather than JSON: requests from some cloud provider ranges,
some bots, scanner paths (`/wp-…`, `/.git`, `/.env`, `*.php`…), and fake browsers. A desktop Chrome `User-Agent`
sent without the `sec-ch-ua` and `sec-fetch-mode` headers a real browser sends is refused: a script should send its
own `User-Agent`, not a browser's (see Identify your client above). `robots.txt` is served by the proxy.

## Timeouts and limits

- The request headers must arrive within 10 s.
- An answer that takes more than 50 s becomes `504`.
- When every API server is busy, requests wait up to 10 s, then get `503`. `503` also during maintenance.
- No limit on the size of the body at the proxy; the API limits the length of the texts of a document.

## Errors

Errors are JSON, in an envelope:

```json
{"status": "error", "errors": [{"location": "body", "name": "Forbidden", "description": "Authentication required"}]}
```

`location` is `body`, `header`, `querystring` or `path`; `name` the field or the reason; `description` the message.
One exception: an invalid parameter or body (wrong type, missing field, not JSON) gets FastAPI's `422`:
`{"detail": [{"loc": […], "msg": "…", "type": "…"}]}`. Some parameters are checked by the route itself and get the
`400` above instead, e.g. the `limit` of `GET /partner-outings`.

| Status | When                                                                                                    |
| ------ | ------------------------------------------------------------------------------------------------------- |
| 400    | the request breaks a rule of the API (an association not allowed, `offset + limit` over 10000…), or an `Origin` not allowed |
| 401    | invalid or expired token, failed login                                                                  |
| 403    | an account or a role is needed, the document is protected or not yours, the account is blocked          |
| 404    | unknown route or document                                                                               |
| 405    | method not allowed on this path: the `Allow` header lists those allowed                                 |
| 409    | a concurrent change (see Editing documents), or the request was already made       |
| 415    | the body is not sent as `application/json`                                                              |
| 422    | invalid parameter or body                                                                               |
| 429    | rate limited (see above)                                                                                |
| 500    | an error of the API                                                                                     |
| 503    | the search (Elasticsearch) or another service is unavailable, a budget is spent, maintenance            |
| 504    | timeout at the proxy                                                                                    |

## Editing documents

- **Creating**: `POST /{path}` with the document, its `locales` (one per language) and its `associations`. The
  answer gives its `document_id`.
- **Changing**: read the document with `GET /{path}/{id}?e=1` (as stored, for editing), then
  `PUT /{path}/{id}` with `{"message": "what changed", "document": {…}}`. The document, each locale and the
  geometry carry a `version`: send them back as read. If someone changed them meanwhile, the answer is
  `409` (`version of document has changed`, `concurrent modification`...): read again, merge, retry.
- **Protected documents** can only be changed by moderators (`403` otherwise). The personal documents can only be
  changed by their owners and the moderators: an outing by its participants, a profile by its user, an incident
  report by its author and its linked users, a personal article or a personal image by its author.
- **Associations**: `POST /associations` and `DELETE /associations` with
  `{"parent_document_id": …, "child_document_id": …}`. Only some pairs of types can be associated, and a few
  associations cannot be removed (the main or last waypoint of a route, the last route or the last participant of
  an outing): `400`.
- **Deleting**: users may delete their own outings, incident reports and personal articles and images within 30
  days of their creation; an outing only once its other participants are unlinked. Anything else is for the
  moderators.
- **Moderators only**: protecting a document, masking a version, reverting, merging and unmerging, deleting and
  restoring, deleting a locale, creating areas, creating and changing maps, blocking users, and the other
  moderation routes.
  Their operations say so in the routes.

## Languages

The languages are `fr`, `it`, `de`, `en`, `es`, `ca`, `eu`, `sl` and `zh`.

- `pl` (preferred language), on the listings and the search: each document comes with its locale in that language
  if it has one, else with the best other one (in the order `fr`, `en`, `it`, `de`, `es`, `ca`, `eu`, `sl`, `zh`).
  Without `pl`, all its locales.
- `l`, on a document read: only the locale in that language.
- `cook`, on a document read: one locale, as `pl` chooses it, with its Markdown rendered as HTML in `cooked`.

## Pagination

The listings take `offset` (from 0) and `limit`; the document listings answer `{"documents": […], "total": …}`.
The feeds and `/documents/changes` take no `offset`: send the `pagination_token` of an answer as `token` for the
next page. A `limit` over the maximum is lowered to it, not refused, except on `GET /partner-outings`, which
answers `400` (`invalid limit`): keep it within the maximum.

| Listing                                            | Default `limit` | Maximum                                    |
| -------------------------------------------------- | --------------- | ------------------------------------------ |
| documents (`GET /{path}`)                          | 30              | 500, and `offset + limit` 10000 at most    |
| search (`GET /search`), per type                   | 10              | 50                                         |
| feeds (`/feed`, `/personal-feed`, `/profile-feed`) | 10              | 50                                         |
| `/documents/changes`                               | 30              | 50                                         |
| `/associations-history`                            | 50              | 500                                        |
| partner outings                                    | 100             | 300                                        |
| user removals, deleted documents, orphan images    | 30              | 100                                        |

## Caching

- Document reads, their `info` and their history answer with an `ETag`. Send it back in `If-None-Match`: `304 Not
  Modified`, with no body, if the document did not change.
- Some answers say how long they can be kept (`Cache-Control`): avalanche bulletins (5 min, a week once over),
  partner outings (2 min), map layers, the image proxy (1 day), `/openapi.json` (5 min). The answers about the user
  are never kept (`no-store`).
- No cache stands in front of the API: cache on your side, and prefer `If-None-Match` to reading again.

## CORS

The API, not the proxy, answers CORS, for the origins of its settings only (the camptocamp.org interface): there is
no `*`. A request sent with an `Origin` header that is not allowed is refused (`400`, `Origin … not allowed`), on any
route.

- **Servers, scripts and native applications**, which send no `Origin`, are not concerned: they can call the API
  directly (with their own `User-Agent`, see above).
- **A web site that calls the API from its visitors' browsers** (JavaScript `fetch`, `XMLHttpRequest`, a map
  library loading the API…) is blocked by default: the browser sends the page's `Origin`, and the API refuses it.
  To be allowed, ask for an exception (see Terms of use above), or open an issue on
  [c2corg/v6_api](https://github.com/c2corg/v6_api/issues) giving the exact origin(s) (`https://www.example.org`, scheme and host, with the port if not the default one),
  what the site does with the API, and how to reach you. Until it is granted, or instead of it, call the API from
  your own server and serve the result to your pages.
- Only the proxy's own `429` and `503` answers carry `Access-Control-Allow-Origin: *`. A browser client can read
  `Content-Type`, and `Retry-After` on the answers that carry it (`Access-Control-Expose-Headers`).

## Search filters

The document listings take search filters: each listing describes its own in the parameters of its route (generated
from the search mappings). A list of values is comma separated, a range is `min,max` with one side optional.
Examples:

- `GET /routes?act=skitouring&a=14067&pl=fr`: ski touring routes of an area, in French when possible.
- `GET /waypoints?wtyp=summit&walt=4000,`: summits of 4000 m or more.
- `GET /outings?act=snow_ice_mixed&date=2026-01-01,2026-01-31`: outings of January 2026.
- `GET /search?q=mont%20blanc&t=w,r&pl=en`: a word in the titles of waypoints and routes.

## Stability

The API is not versioned: it changes with the camptocamp.org interface, which is its main client. New fields and
routes are added without notice; removals and changes of behaviour are rare and are announced in the
[changelog](https://github.com/c2corg/v6_api/wiki/Changelog). Ignore the fields you do not know, and follow the
[source](https://github.com/c2corg/v6_api) for the details.
