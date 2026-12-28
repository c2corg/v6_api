# The camptocamp.org API

The rules every route follows: authentication, rate limits, errors, caching, pagination... The routes themselves
are in the [OpenAPI document](https://api.camptocamp.org/openapi.json), browsed with
[Swagger UI](https://api.camptocamp.org/docs) or [ReDoc](https://api.camptocamp.org/redoc). This guide heads both.

## Terms of use

Camptocamp.org is a collaborative guidebook run by a non-profit association of volunteers. Before you build an
application or a service on the API, read [Use of Camptocamp's API](https://www.camptocamp.org/articles/1975413):
it tells how to ask the association. In short:

- **Ask first**, and **identify your application** on every request.
- **Respect the licences**: credit the authors and camptocamp.org, and reuse no personal content in a commercial
  application without an agreement.
- **Give back**: link each document you show to camptocamp.org, where your users can correct it.

The conditions:

1. **Licences and terms of service**: follow the [terms of service](https://www.camptocamp.org/articles/106731) of
   camptocamp.org and the [licence](https://www.camptocamp.org/articles/106728) of each document (`license`, see
   Overview below):
   - [CC BY-SA](https://creativecommons.org/licenses/by-sa/3.0/) (attribution, share alike): the collaborative
     documents, which can be reused and adapted, crediting their authors and camptocamp.org and sharing the
     changes under the same licence;
   - [CC BY-NC-ND](https://creativecommons.org/licenses/by-nc-nd/3.0/) (attribution, non commercial, no
     derivatives): the personal documents, among them the outings and many images. They **cannot be reused in a
     commercial or freemium application** without a specific agreement;
   - the copyrighted images cannot be reused at all.

   In all cases, credit the authors and the images, and link to the document on camptocamp.org
   (`license.attribution_url`, the history page of the document, lists its authors).
2. **Annual membership**: running the servers has a cost. A professional or commercial project, or a third-party
   application with a regular traffic, joins the Camptocamp association every year, as a legal person (a company,
   an organisation), on [HelloAsso](https://www.helloasso.com/associations/camptocamp-association), for as long as
   its service uses the API. A purely volunteer, academic, research or non-profit project: contact the association
   to discuss it.
3. **"Edit on camptocamp.org"**: each document shown carries a clear button or link to camptocamp.org, so that
   your users can correct what they see there, rather than errors lingering in your application. For the
   collaborative documents, link their edit page: `https://www.camptocamp.org/{path}/edit/{id}/{lang}`, e.g.
   `https://www.camptocamp.org/routes/edit/56789/fr`. The personal documents (outings, profiles, incident reports,
   personal articles and images) can only be changed by their authors: link their page instead,
   `https://www.camptocamp.org/{path}/{id}/{lang}`.
4. **Identify your application**: send a `User-Agent` or a `Referer` that names the application and how to reach
   you (see Identify your client below), so that the association can contact you about a problem or a peak of
   traffic before limiting or blocking it.
5. **Calls from a browser**: give the association the origins of your site, to be allowed by CORS (see CORS below).
6. **Reasonable use**: stay within the rate limits, and cache what you read (see Rate limiting below).
7. **Changes**: the association pays for the infrastructure and the moderation, and may change these conditions,
   the limits and the technical rules at any time.

Also:

- **No guarantee**: the content is written by the community, about a dangerous activity. It can be incomplete,
  out of date or wrong, and is given without any guarantee; nor is the API's availability guaranteed. Tell your
  users so, and show the date of the information and its source.
- **Personal data**: the profiles, outings and other personal documents hold data about their authors, who can
  change, mask or delete them, and remove their account. Do not keep copies of them longer than needed: read them
  again, and drop what is no longer served.
- **Your users' accounts**: see Authentication below.

A non-commercial, open source or collaborative project? The association already works with community and
scientific projects, such as [YETI](https://www.camptocamp.org/yeti) (snow safety) and SERAC (accidents and
incidents): get in touch to explore a cooperation.

## Stability

The API is not versioned: it changes with the camptocamp.org interface, which is its main client. New fields and
routes are added without notice; removals and changes of behaviour are rare and are announced in the
[changelog](https://github.com/c2corg/v6_api/wiki/Changelog). Ignore the fields you do not know, and follow the
[source](https://github.com/c2corg/v6_api) for the details.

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

  `GET /{path}` lists them, `GET /{path}/{id}` reads one, `POST /{path}` creates one (not for `profiles`: a profile
  is created with its account, at registration), `PUT /{path}/{id}` changes it.
- **Licence of the content**: given in each document read (`license`). The collaborative documents (waypoints,
  routes, books, areas, collaborative articles and images) are under
  [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/), the personal ones (outings, profiles, incident
  reports, personal articles and images) under [CC BY-NC-ND 3.0](https://creativecommons.org/licenses/by-nc-nd/3.0/);
  some images are copyrighted. `license.attribution_url` is the history page of the document, which lists its
  authors: link it where you reuse the content (see Terms of use above).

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
  (`403`, see When a request fails below), and anonymous clients are the first ones to be limited or blocked.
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

**An application that signs its users in** sends their username and password to the API only, over HTTPS, at
login: never store the password, nor log it, keep the token instead. Use the account only for what the user asked.
For automated writes, ask the association for a robot account.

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
- The operations the API itself limits declare their `429`, and their limits in `x-rate-limit`: the values of the
  moment, which may change too.
- An account that keeps going over its write quota can be **blocked**.

What to do:

- On `429`, wait `Retry-After` seconds before retrying, and slow down.
- Cache what you read (see Caching below), and send a `User-Agent` that names your application and how to
  reach you (see Identify your client above).
- For heavy automated editing, or a higher volume, ask the association.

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
| 410    | a deleted document (restored, it answers again)                                                         |
| 415    | the body is not sent as `application/json`                                                              |
| 422    | invalid parameter or body                                                                               |
| 429    | rate limited (see above)                                                                                |
| 500    | an error of the API                                                                                     |
| 503    | the search (Elasticsearch) or another service is unavailable, a budget is spent, maintenance            |
| 504    | timeout (see When a request fails)                                                                      |

## When a request fails

- **`403` with an HTML page** (not JSON): the request was refused before reaching the API, as some automated
  traffic is, and the programs that pretend to be a browser. Send your own `User-Agent` (see Identify your client
  above); if you are refused all the same, contact the association.
- **`504`**: the answer took more than 50 s. Ask for less (a smaller `limit`, fewer filters).
- **`503`**: the API or a service it uses is overloaded, unavailable or in maintenance. Retry later, slowly.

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

## Markdown

The texts of the documents are written in Markdown, with extensions of camptocamp.org (links to documents, images,
pitches...). [The Markdown of camptocamp.org](https://github.com/c2corg/v6_api/blob/master/c2corg_api/markdown/README.md)
documents the syntax, and how to show the HTML rendered by the API (`cook` below, and `POST /cooker`).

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

- Document reads, their `info`, their `preview` and their history answer with an `ETag`. Send it back in
  `If-None-Match`: `304 Not Modified`, with no body, if the document did not change.
- Some answers say how long they can be kept (`Cache-Control`): avalanche bulletins (5 min, a week once over), the
  danger and snow of the avalanche regions (5 min), their list and polygons (1 hour), partner outings (2 min), map
  layers, the image proxy (1 day), `/openapi.json` (5 min). The answers about the user are never kept (`no-store`).
- No cache stands in front of the API: cache on your side, and prefer `If-None-Match` to reading again.

## CORS

CORS is allowed for the origins of the settings of the API only (the camptocamp.org interface): there is no `*`. A request sent with an `Origin` header that is not allowed is refused (`400`, `Origin … not allowed`), on any
route.

- **Servers, scripts and native applications**, which send no `Origin`, are not concerned: they can call the API
  directly (with their own `User-Agent`, see above).
- **A web site that calls the API from its visitors' browsers** (JavaScript `fetch`, `XMLHttpRequest`, a map
  library loading the API…) is blocked by default: the browser sends the page's `Origin`, and the API refuses it.
  To be allowed, ask the association (see Terms of use above), giving the exact origin(s) (`https://www.example.org`,
  scheme and host, with the port if not the default one), what the site does with the API, and how to reach you. Until it is granted, or instead of it, call the API from
  your own server and serve the result to your pages.
- A browser client can read `Content-Type`, and `Retry-After` on the answers that carry it
  (`Access-Control-Expose-Headers`).

## Search filters

The document listings take search filters: each listing describes its own in the parameters of its route (generated
from the search mappings). A list of values is comma separated, a range is `min,max` with one side optional.
Examples:

- `GET /routes?act=skitouring&a=14067&pl=fr`: ski touring routes of an area, in French when possible.
- `GET /waypoints?wtyp=summit&walt=4000,`: summits of 4000 m or more.
- `GET /outings?act=snow_ice_mixed&date=2026-01-01,2026-01-31`: outings of January 2026.
- `GET /search?q=mont%20blanc&t=w,r&pl=en`: a word in the titles of waypoints and routes.
