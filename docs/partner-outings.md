# Partner outings

The `/metaskirando` view of the UI shows, next to the outings of Camptocamp, the outings reported on partner
sites ([skitour.fr](https://skitour.fr), [gulliver.it](https://www.gulliver.it), [bivouak.net](https://www.bivouak.net)
[gipfelbuch.ch](https://www.gipfelbuch.ch), [skitourenportal.eu](https://skitourenportal.eu) and
[on-ice.it](http://www.on-ice.it/onice/), all on by default). The API does not proxy the partner sites
at request time: the harvester of [docs/harvest.md](harvest.md) runs each source every 15 minutes into its own tables,
and `GET /partner-outings` merges those rows with the c2c outings of the same period.

```
harvest_tick (c2corg_api/harvest) -> PartnerHarvester partners.<name> (jobs/harvest_partner_outings.py)
  -> adapter (c2corg_api/partners/sources/<name>.py, pure) -> run_source: upsert, areas, health
  -> guidebook.partner_outings / partner_routes / partner_*_waypoints / partner_sources / partner_lookups
     (+ harvest_sources: schedule, errors; routes: jobs/partner_routes.py)
  -> GET /partner-outings, GET /partner-outings/sources (views/partner_outings.py), GET /partner-routes
     (views/partner_routes.py, partners/route_matching.py), GET /health (harvest)
```

- An adapter only turns the answers of the site into `HarvestedOuting` objects. It gets its HTTP transport and its
  lookup cache from the job, so it runs unchanged on recorded fixtures.
- Each adapter is a harvester of the shared framework (`c2corg_api/harvest`, [docs/harvest.md](harvest.md)), named
  `partners.<name>` with one source (`partners.skitour:outings`): the harvest tick schedules it, the policy backs it
  off after errors, `harvest_sources` keeps its schedule and errors, and `/health` reports it under `harvest`.
- The job locates the outings published without coordinates from their hints (summit name, region, country: see
  [Outings without coordinates](#outings-without-coordinates)), stores the rows (one per source and external id),
  assigns the c2c areas that contain the point of each outing, records the health of each source, and a second job purges
  the lookups older than their retention (`partner_lookups` is a cache of the partner sites, not data).
- **Kept forever.** By default (`partners_retention=""`) no outing and no GPX track is ever purged: there is no 31-day
  (or any) retention. The 31 days are only the widest window of one `GET /partner-outings` query (and of the UI; 366
  with `w`), not how long the rows live. Setting `partners_retention` is the only way to have the purge job delete
  outings (and, by cascade, their tracks); that purge job is scheduled even when the harvest is off.
- **Stored, never served.** A partner outing row also keeps `texts`: the free texts of the report (plain text, keyed by
  kind: `narrative`, `conditions`, `access`, `snow`, `equipment`; `TEXT_KINDS` in `partners/model.py`), for later uses
  (search, statistics) under the partners' agreement. They are never in an answer of the API (`GET /partner-outings`
  selects its columns, a test checks no text leaks), and never real in a fixture (see the recording). `gpx_url` is the
  link to the public GPX file of the report (gulliver.it: its first track; skitour.fr: `gpx`, only when the author
  attached a file); the points of the file are read by a slower
  second phase ([GPX tracks](#gpx-tracks)).
- **Backfill.** The harvest only reads the latest reports. Importing the history of a site is not done
  ([c2corg/v6_api#2763](https://github.com/c2corg/v6_api/issues/2763)); the design allows it: rows are upserted by
  `(source, external_id)`, kept forever by default, and an adapter can page further back with a wider `since`.
- The design is in `doc/meta/A2_HARVESTER.md` of c2corg/metaskirando-archive.
- Diagram: [partner outings](https://c2corg.github.io/v6_api/architecture/metaskirando.html) (the job, the tables,
  the API, and each partner site), linked from the [background jobs](https://c2corg.github.io/v6_api/architecture/batch.html).

## Integration points

How the job reaches each site (`partners/sources/<name>.py`; delay and budget are the `rate` of the adapter, a spent
budget makes the run `down`). Every request carries our User-Agent.

| Source | Interface | Requests of a run | Delay, budget | Position |
| --- | --- | --- | --- | --- |
| skitour.fr | JSON API `https://skitour.fr/api/sorties` (`c=1&l=200&j=<days>&p=<page>`, never `g=1`: it keeps only the outings that have a GPX), header `cle: $SKITOUR_API_KEY` | pages of 200 outings, + 1 page of `/api/topos` (100 topos, cached as `topo:<id>`, cycling: the facts of the routes) | 1.1 s, 10 | coordinates in the answer; all the summits and the start as places ([waypoints](#waypoints-of-the-outings)) |
| gulliver.it | the public pages of the site: the HTML fragments `wp-json/gulliver/front_page/comments?sorting=id\|date`, then the page of each new report (≤ 80, cached) and of each new route (≤ 30, cached) | 2 + 80 + 30 at most | 2 s, 112 | start point of the route; Cloudflare challenge from datacenter addresses (`blocked`) |
| gulliver.it and skitour.fr GPX | public `https://` `.gpx` files (`gpx_url`; skitour.fr: `/sorties/gpx/<id>.gpx`, no key needed), second phase `jobs/partner_tracks.py` | `partners.tracks_per_run` (3) | `partners.tracks_interval_seconds` (10 s at least) | the track, in `partner_tracks` |
| bivouak.net | RSS feed `rss/outings/outings.rss` (change detector), then HTML scraping: `topos/liste_des_sorties.php?id_sport=1\|2\|8\|4\|16` (only the sports new in the feed, all every 3 h), then `sortie-<id>-*.html` detail pages (≤ 10 new, cached) | 1 when nothing is new; 1 + 5 + 10 at most | 10 s (`robots.txt`), 16 | `data-lat`/`data-lng` of the detail page, else hints |
| gipfelbuch.ch | HTML scraping: `/verhaeltnisse/uebersicht`, then the page of a report for its map, once per summit (≤ 15 new, cached) | 1 + 15 (+ 2 spare) | 2 s, 18 | `data-lat`/`data-lon` of the map, else hints |
| skitourenportal.eu | HTML scraping: the portal pages of 5 Austrian states (`/salzburg`...), 2 pages each (`?page=2`); no detail page | 10 at most | 3 s, 12 | map markers of the pages, else region (`regions/skitourenportal.json`) and hints |
| on-ice.it | HTML scraping over plain `http`, ISO-8859-1: `onice_reports.php?type=0` (+ the second page while new), `onice_view_report.php?type=&id=` detail pages (≤ 15 new, cached) | 2 + 15 | 2 s, 17 | none on the site: hints only |

## Configuration

Non-secret settings: `config/env.default`, overridden for the dev stack in `config/env.dev`, rendered in
`common.ini` (`make load-env`).

| env key | ini key | default | meaning |
| --- | --- | --- | --- |
| `harvest_partners_enabled` | `harvest.partners.enabled` | `true` (`false` in `env.test`) | the scheduler harvests the partner sources, whatever `harvest.enabled`; `make harvest-partners` refuses to run unless a source is on or `--force` is given |
| `harvest_partners_<name>_enabled` | `harvest.partners.<name>.enabled` | empty (all the sources on) | one source: `true`/`false`, empty as `harvest.partners.enabled` (absent is empty). skitour without `SKITOUR_API_KEY` is `disabled` (not an error) |
| `partners_interval` | `partners.interval_minutes` | `15` | minutes between two runs of a source (its harvest policy); base of the backoff |
| `partners_retention` | `partners.retention_days` | empty | empty or `0` (the default): the outings and their tracks are kept forever, nothing is purged (a query of the API lists 31 days at most: a display window, not a retention). Set: outings older than that many days are not stored, and purged with their tracks |
| `partners_lookup_retention` | `partners.lookup_retention_days` | `30` | `partner_lookups` rows (cached route, detail and summit lookups, and the job's resolutions of location hints: a cache, not data) older than that are purged |
| `partners_tracks_per_run` | `partners.tracks_per_run` | `3` | GPX tracks read after the outings of a run (`0`: none); see [GPX tracks](#gpx-tracks) |
| `partners_tracks_interval` | `partners.tracks_interval_seconds` | `10` | seconds between two GPX files (10 at least) |
| `partners_transport` | `partners.transport` | `http` (`fixtures` in `env.dev`) | `http`: the real sites; `fixtures`: recorded answers, no network |
| `partners_fixtures_dir` | `partners.fixtures_dir` | empty | empty: `c2corg_api/tests/partners/fixtures` |
| `partners_allow_synthetic` | `partners.allow_synthetic` | `false` (`true` in `env.dev` only) | fixture mode may run on a manifest with `synthetic: true`. Otherwise the source is `failing` (ERROR log, detail says why) and nothing is stored: hand-made data can never be published by accident |

Secrets come from the environment only, never from the ini files.

- `SKITOUR_API_KEY`: the key of the skitour.fr API. Without it the source is `disabled` (`status_detail`: `SKITOUR_API_KEY not set`): not a failure, no backoff, the other sources run, `/health` stays ok. Ask skitour.fr for a key; do
  not reuse any key found in old code.
- Gulliver needs none today.
- In fixture mode no secret is needed.

## Statuses of a source

`GET /partner-outings/sources` (and `partners` in `GET /health`) tell the state of each source after its last run.

| status | meaning | counts as a failure |
| --- | --- | --- |
| `never_run` | no row yet: the job has not run since the source exists (`/partner-outings/sources` lists every known source, with or without a row) | no |
| `ok` | the run went through, nothing skipped for an error | no |
| `degraded` | the run stored its outings, but some items could not be parsed (below the failure threshold), or some lookups failed (`lookup_failed` in `last_skipped`) | no |
| `failing` | a bug, too many unparsable items (more than 3 and 10%), or a storage error: nothing stored | yes |
| `blocked` | the site refuses us: 401/403/429 or an anti-bot challenge page (Cloudflare) | yes |
| `down` | the site does not answer: 5xx, timeout, or the request budget of the run is spent | yes |
| `disabled` | the source does not run by choice: a secret is missing, or it is switched off (`status_detail` says which: `not configured`, set when the scheduler starts) | no |

A failed run (`failing`, `blocked`, `down`) is an error of its harvest source (`PartnerRunFailed`, in
`harvest_sources.last_error`): the harvest policy waits 1 x, 2 x, 4 x... the interval (at most 16 x) before trying
again. `blocked` is not `down`: a blocked source needs an agreement or an allowlisting from the
partner, retrying more often only makes it worse. `status_detail` never contains a secret.

A source that fails never stops the other sources, and its previous outings stay stored (forever, unless `partners_retention` is set).

**Lookups fail one item, not the run.** A listing page that answers 5xx or times out makes the run `down`, but a
secondary request for one outing (a gulliver route, a bivouak detail page, a gipfelbuch summit page) does not: through
`partners.lookups.LookupRequests`, the outing keeps its hints (region, summit name, country) for the job to locate,
`lookup_failed` is counted in `last_skipped`, nothing is cached (the next run asks again), and the run is `degraded`.
After 3 failures in a row the site is taken for down for the rest of the run: the remaining lookups are deferred
(`route_lookup_deferred`, `location_deferred`, `summit_lookup_deferred`). A block (`SourceBlocked`: 401/403/429,
challenge page) on a lookup still stops the run: `blocked`. In fixture mode, a page missing from the recording is a
failed lookup too.

## Outings without coordinates

Some sites give no position for some or all of their outings (gipfelbuch, skitourenportal, on-ice.it, bivouak beyond its lookup
cap), only hints in `HarvestedOuting`: `summit_name` (+ `elevation_max`), `region` and `country` (ISO alpha-2). Before
storing, the job (`c2corg_api/jobs/partner_locations.py`) resolves them, in order:

1. **Summit.** The c2c waypoints of type `summit` or `pass` (not redirected) whose title, in any locale (each part of
   `A / B` alone), has the same folded name (`c2corg_api/partners/places.py`: case, accents, `ä`/`ae`, `ß`/`ss`,
   punctuation, text in brackets and a trailing elevation ignored, `Riedberger Horn` = `Riedbergerhorn`,
   `St` = `Saint`, and the Gulliver order put right: `Giradili (Punta)` = `Punta Giradili`, `Aigle (Pitre de l')` =
   `Pitre de l'Aigle`; only a summit or pass word in the brackets, not `Rifugio`, `Falesia` or a place); within
   50 m of `elevation_max` when the partner gives it; inside the c2c area of the country when it gives one
   (`partners/regions/countries.json`: ISO code -> country area). Failing that, and only with an altitude, the name
   without its generic words (`Pointe de la`, `Piz`, `Monte`, `Gr.`, `Hoher`...): `Galise` (3340 m) finds
   `Pointe de la Galise` (3343 m). Two candidates or more: no match. The outing gets the point of the waypoint,
   `geom_quality = 'summit_match'`, and the areas of that point.
2. **Region.** The region text through the table of the source (`partners/regions/<source>.json`, `region_map.lookup`):
   the centroid of its first area, `geom_quality = 'area_centroid'`, and `area_ids` from the table plus the country
   (not the areas around the centroid, which the purge does not recompute either). A `<region> - <district>` text
   (gulliver's `Piemonte - CN`) is looked up whole, then by its district, then by its region. Tables: skitourenportal
   (Bundesländer), onice and gulliver (Italian regions and provinces).
3. **Country.** No point; `area_ids` is the country area alone, so the outing is listed under its country.

Otherwise the outing has no position and no area. `geom_quality` tells the UI how far to trust the point: `summit`,
`start` and `route` are given by the partner; `summit_match` (a guess by name) and `area_centroid` are found by the job
and shown as approximate, as any unknown value.

Each resolution is cached in `partner_lookups` under the source (`resolve:summit:<folded name>|<altitude>|<country>`,
`resolve:area:<id>`), misses too, and expires with the other lookups (`partners.lookup_retention_days`): a summit added
to c2c is found within that delay. The uncached summits of a run are looked up together: one scan of the titles of the
summit and pass waypoints (the waypoints table, then the locales by their `document_id` index; when every hint has an
altitude, only the waypoints within 50 m of one), folded in Python, then the point and the country areas of the
matches only (primary key, GiST index of the areas). The names are folded in Python rather than in SQL: the databases
have no `unaccent`, and `translate()` with the accent table costs about 25 µs a title in PostgreSQL (1.4 s for the
52 000 locales of the demo database), where the scan and the Python fold take 70 ms for the 3 200 summit and pass
titles of the demo (production has about 25 times more: about 1.5 s, only on runs that meet a new summit name).

## Partner routes

When a site gives the route of a report an identity of its own, the adapter adds it to the outing
(`HarvestedOuting.routes`, `partners/model.py` `HarvestedRoute`: `external_id`, `title`, a `url` only for a source that
cannot build it, and the `facts` of the site, below). The job stores it twice, in the transaction of the outings:

- **on the outing**, in `guidebook.partner_outings.routes` (JSONB): the routes the outing names, in the order followed,
  the main route first (a skitour.fr outing can link several topos). Only `{id, title}` and a `url`: the outing names its
  routes, it does not describe them;

  ```json
  [{"id": "565", "title": "Roc Rouge, De St François Longchamp"},
   {"id": "10191", "title": "Cialma", "url": "https://www.gulliver.it/itinerari/cialma/"}]
  ```

- **in `guidebook.partner_routes`** (`PartnerRoute`, `jobs/partner_routes.py`), one row per `(source, id)`: the route
  itself, shaped as a c2c route so that the UI shows it with the components it has for those.

| Source | Route | Route `id` | Link of the route: built from the `id` (`route_url`) or stored with the row |
| --- | --- | --- | --- |
| skitour.fr | the topos linked to the outing (`topos[]` of `/api/sorties?c=1`) | topo id | built: `https://skitour.fr/topos/<id>` |
| bivouak.net | the topo of the breadcrumb of the detail page | topo id | built: `https://www.bivouak.net/topos/topo-<id>.html` (the site ignores the slug) |
| gipfelbuch.ch | the route named under the summit in the listing | the names, folded: `name:<summit>\|<altitude>\|<route>` | stored (the ids are names, no page can be built from them): the link read on the page of a report about the same route, when there is one |
| gulliver.it | the itinerary of the report (`comment_post_ID`) | post id (WordPress) | stored: the report link without its date and id (no page of the id could be verified: the site answers 403 to our sandbox) |
| skitourenportal.eu, on-ice.it | no route concept: not stored (NULL) | | |

**Tri-state.** An outing is re-read for a few days (`OVERLAP_DAYS`) and can change, so `HarvestedOuting.routes` says
what the run saw: `None` (the default) = it did not read them (a bivouak.net detail page over the cap of the run), the
stored routes are kept (`COALESCE(excluded.routes, partner_outings.routes)`, for that column only); `()` = read, the
outing names none (an author removed the topo): stored as `[]`, which overwrites. NULL in the table is an outing never
read for its routes, and what the sites with no route concept (skitourenportal.eu, on-ice.it) leave: not stored.
skitour.fr, whose listing is read every run, and gipfelbuch.ch (the route is under the summit of the listing) return
`()` when there is none; bivouak.net returns `None` when the page that gives the route was not read, or was cached
before the topos were read (no `topo` key). The row of a route is never deleted with the outings that named it
(`last_seen_at` lets the API hide it later).

A bivouak.net detail page is cached per outing (`sortie:<id>` in `partner_lookups`, one request for good, empty answers
too): a topo an author adds to a report after its page was read is only seen when that cache entry expires
(`partners.lookup_retention_days`, 30 days by default), the outing keeping the routes it has meanwhile.

**The row** (`partner_routes`). A run reads many outings of a route; the newest outing that has each datum gives it, and
every datum is dated, so an older outing (backfilled later, replayed by the fill) never replaces a newer one. The merge
with the stored row is done by the upsert itself, in SQL (`jobs/partner_routes.py` `sightings`, `route_row`, `_merge`):
two runs meeting on a new route cannot overwrite each other.

| Column | What it holds |
| --- | --- |
| `source`, `external_id` | the key, the id the outings name the route by |
| `title`, `title_date`, `lang` | the title of the newest outing that named it, and its date: an older outing, backfilled later, does not replace it |
| `url` | only when the adapter cannot build it (`stored_url`) |
| `activities` | the union of the activities of its outings |
| `facts` | JSONB, what the site says, [below](#facts-of-a-route) |
| `outing_facts`, `outing_facts_date` | JSONB, what the outings that followed the route alone say, and the date of the newest of them; served under `facts` |
| `licence` | the licence of the facts the site publishes (`ROUTE_LICENCE` of the adapter: `CC BY-SA 4.0` for the topos of skitour.fr, null otherwise): not of `outing_facts` |
| `geom`, `geom_quality`, `geom_date` | the start the site gives (`start`), else the point of its newest outing that has one (`summit`, `route`, `start`; the points the job guessed are not where a route is), and the date of that outing. The start of the site is never replaced by a summit |
| `area_ids` | the areas of `geom` (as the outings') |
| `first_seen_at`, `last_seen_at`, `facts_fetched_at` | when the route was first and last read (`last_seen_at` never goes back), and when the site last gave facts |

What is **not** stored, but derived: its outings (those that name it, `routes @> [{"id": ...}]`, by the GIN index
`partner_outings_routes_idx`): the count and the dates; and the c2c route it is (`match`, below). No index on `geom` nor
`area_ids`: nothing filters on them (add one with the endpoint that does).

`GET /partner-outings` gives each item `routes: [{id, source, url, title}]` for both sides (`id` is
`<source>:<route id>`, `c2c:<id>` for the routes a c2c outing is associated with, `url` null): the title and link the
outing kept. The route itself is `routes` of the answer with `for_route` or `for_waypoint`
([below](#the-outings-of-a-route-or-a-waypoint-for_route-for_waypoint)) and `GET /partner-routes`.

**The migration does not fill the table** (the API is deployed alone: `alembic upgrade head` runs while the previous
version still serves). After it, run once `make fill-partner-routes` (`scripts/jobs/fill_partner_routes.py`, in the app
container; `--batch` sets the outings per transaction): it replays the stored outings through the code of the harvest
(`fill_routes`: the routes and their areas a batch at a time, then the links of their outings once for all of them), safe
to run again and while the harvest runs. Until then `GET /partner-routes` and the `routes` of the answers are empty. The facts of the sites arrive as
the next runs read them.

### Facts of a route

`partner_routes.facts` holds what is known of **the route itself** (not of the day), keyed by the **names of the c2c route
fields** (`models/route.py`), their values checked against c2c's scales and bounds on the way in
(`partners/normalise.py` `route_facts`, `ROUTE_FACT_FIELDS`):

| Key | Note |
| --- | --- |
| `elevation_min`, `elevation_max`, `height_diff_up`, `height_diff_access`, `route_length` (m) | `elevation_min` is the start altitude when the site gives a top too |
| `orientations` | |
| `ski_rating` | c2c has one: the **hardest** passage. `ski_rating_min` (the easiest, a range for a Blachère grade) has no c2c field |
| `global_rating`, `engagement_rating`, `rock_free_rating`, `rock_required_rating`, `ice_rating`, `mixed_rating`, `hiking_rating`, `snowshoe_rating`, `via_ferrata_rating`, `mtb_up_rating`, `mtb_down_rating`, `ski_exposition` | only a grade written on c2c's scale |
| `grades_raw` | the grades of a scale c2c does not have, as written (`{"grade_mtb_up": "MC+"}`: at most 8, 32 characters); not a c2c field |
| `start`, `summits` | `{name, elevation, lon, lat}`: what the site gives; they link the route to the waypoints ([below](#waypoints-of-the-routes)); `summits` is not served |

Where they come from, over each other:

1. **what the site says of the route** (`HarvestedRoute.facts`): gulliver.it (its route page, read for the outing) and
   skitour.fr (the listing of the topos, one page of 100 a run, so every topo is read again every few hundred runs; a
   topo not cached yet has no facts until a later read of the outing; a failing page never fails the run; the start of a
   topo is its `depart`, its `expo` 1 to 4 is `ski_exposition` `E1` to `E4`, its alpine grade is `global_rating` when it
   is c2c's (`PD-`), else `grades_raw.difficulte`). The topos have no summits in the listing, so skitour.fr routes have a
   `start` and no `summits` yet;
2. **what the outings that followed the route alone say**, for the sites with no route page (bivouak.net, gipfelbuch.ch)
   and for what the site does not say: `elevation_max`, `height_diff_up`, `orientations`, `ski_rating` (the highest of the
   outing) and `ski_rating_min`, per fact the newest outing that has it. An outing of several routes says nothing of one of
   them (the height difference is that of the day, not of each topo).

The two are stored apart (`facts`, `outing_facts`) and served as one, the site's over the outings': a fact the site does
not give is the newest outing's, and keeps following the outings. A new reading of the site replaces the keys it has and
keeps the others (a fact a site stopped giving stays); a read without facts (budget spent, site failing) changes nothing.
The newest outing that followed the route alone leads `outing_facts`, the older ones fill in what it lacks.

### GET /partner-routes

The partner routes of **a c2c waypoint or a c2c route**: what the page of a waypoint or of a route needs to say "also on
skitour.fr: Roc Rouge, De St François Longchamp, 23 outings, the last on 2026-03-05". It reads the stored routes:

1. The waypoints asked for are resolved through the merges (as the `w` of `GET /partner-outings`): `w=<id>`, or for
   `r=<route id>` (a merged route answers as the one it was merged into) its main waypoint and the waypoints associated
   to it. A waypoint merged into another since (`redirects_to`) and the ones merged into it answer to each other.
2. The partner routes **linked** to those waypoints (`partner_route_waypoints`, any role: see
   [Waypoints of the routes](#waypoints-of-the-routes)) are read, with the count and the dates of the outings that name
   them (`partner_outings.routes`). `act` keeps the routes of those activities, `sources` those sites, `date` the
   outings in the window (a route no outing of the window names is left out; the counts are those of the window).
3. Each route is **matched** to the c2c routes of the same waypoints (below).

Parameters: `w` or `r` (one is required, not both), `all`, `act`, `sources`, `date`, `pl`, `limit`, `offset`, described
in `/openapi`. Two differ from the listing: `r=<route id>` keeps only the partner routes whose best match is that route
(matched against **all** the c2c routes of its waypoints, so the competitors are known; `all=1` gives every partner
route of its waypoints, each with its own `match`, for "other routes here"), and there is **no default window**: without
`date` every stored outing counts (366 days at most when it is given).

The answer is `{total, items}`, the items ordered by `last_outing_date` (newest first), then `outing_count`, then
`id`. Validation, `Cache-Control: public, max-age=120`, the Redis cache (120 s, own key) and the 400 envelope are those
of `GET /partner-outings`; an unknown waypoint or route gives `{"total": 0, "items": []}`.

An item is shaped as an item of a list of c2c routes where the fields are the same (fields in `/openapi`): `type` `r`,
`document_id` **null** (a partner route is no document: `id`, `<source>:<id on the site>`, identifies it, so the UI types
`document_id` as a number or null for its links), `title`, `lang`, `activities`, **the facts flat under their c2c names**
(`elevation_max`, `height_diff_up`, `orientations`, `ski_rating`, `global_rating`..., only those the route has; plus
`ski_rating_min`, `grades_raw`, `start`), `geometry` (`geom` GeoJSON, EPSG:3857, and its `quality`), `areas`, `url` (the
stored one, else built by the adapter), `credit`, `licence`, `outing_count`, `first_outing_date`, `last_outing_date`,
`waypoints` (below) and `match`: `{document_id, title, score, method: "name"}` or `null`.

**The match** (`partners/route_matching.py`, pure). The competing c2c routes of a partner route are those of the
waypoints asked for and of the summits its outings link to, not redirected nor of `quality` `empty` (as the c2c side of
`GET /partner-outings`), one row per locale. For each of them:

- only a route that shares an **activity** with the partner route (the union of its outings') competes;
- both titles are folded to words (`partners/places.py`: no case, accent, punctuation or elevation, the Gulliver order
  put right) minus the **stop words** (`da`, `par`, `de la`, `via`, `von`...; `e` and `o` are the compass right after a
  route word, `Couloir e`, and "and"/"or" otherwise). The **compass** is one word whatever the language and the spelling
  (`Nord-Ouest`, `nord ovest`, `Nordwest`, `NW`; `Nordflanke` is `N` + `Flanke`; `S` and `SE` stay apart), and the normal
  route too (`voie normale`, `via normale`, `Normalweg`, `Klassischer Weg`), and each kind of route (`arête`, `cresta`,
  `Grat`; `couloir`, `canale`; `face`, `parete`, `Wand`; `versant`, `versante`, `Flanke`; traverse, loop, pillar,
  spur, glacier). Text in brackets counts too ("Face N
  (voie Bibollet)"): a route is scored with and without it, the better of the two;
- the words of the **summit** are left out of both sides (the titles of the summit waypoints in every language, the
  summit the partner title names, and the `title_prefix` of the c2c route, where c2c writes the summit: "Roc Rouge" +
  "De St François Longchamp"), and the **score** is the Jaccard index of the rest (words in common over words of
  both) of the best locale. A title with no word left (a topo called by its summit) matches nothing. The summit a
  partner title names is the Gulliver head (`Giradili (Punta) - Gullich` gives `Punta Giradili`), else what comes
  before the first `, `, `: `, ` - ` or ` da ` ("Rocher Blanc, Par la Combe Madame"); Gulliver has no linked summit
  to give it;
- **summit guard**: a locale whose `title_prefix` is another summit than the one the title names does not compete (it
  neither matches nor blocks): their distinctive words (not `Col`, `Pointe`, `Crête`..., the compass or a stop word)
  must have more than half of the shorter set in common, and a hut (`Refuge`, `Rifugio`) is not a summit. So the
  routes of the Colle di Sort or of the Trouma des Boucs are not those of the Cima di Entrelor or of the Mont Gelé.
  The price: "Pic de la Grande Valloire, Tour anti horaire" no longer finds the route that c2c writes under another
  summit of the group (Crête de la Marmottane);
- the best route is the `match` when its score is at least **0.5** and no other competing route is within **0.1** of
  it (a gap of exactly 0.1 is not within; the scores are exact fractions). Two routes of the same name, or of names
  as like the title, give `null`: nothing is claimed that the rules did not settle, as a wrong route next to the
  conditions of a ski tour is worse than none. The other route counts even under 0.5.

**Cost.** At most 8 queries per answer, none per item: the routes of the waypoints by the index of the links by waypoint,
their outings (count and dates) by the GIN index of `partner_outings.routes`, then their links, the titles of those
waypoints, the merges and the c2c routes of their summits (with the titles of the matches), the areas. The match is
computed at every answer, not cached apart from the answer itself (2 minutes).

### The outings of an avalanche region: `region`

`GET /partner-outings?region=FR-14` lists the outings (c2c and partner sites) located in the polygon of an avalanche
region (`GET /avalanche/regions`): `ST_Intersects` with the full polygon, through the spatial indexes of the positions,
where a `bbox` would catch the neighbouring massifs. The outings without position are left out. It is not related to the
`region` text column of `partner_outings` (the massif a site names).

The id is that of **one region valid today** (Europe/Paris): a malformed, unknown or retired one, or one only holding
others (`CH`), is a 400 `invalid region`. It combines with the other filters (AND) and counts as a selection, like `a`
and `bbox`. The default window (14 days) and `limit` do not change.

### The outings of a route or a waypoint: `for_route`, `for_waypoint`

The page of a c2c route or of a c2c waypoint shows "nearby outings, including other sites" with **one call** of
`GET /partner-outings`, built from the geometry of the document (`bbox`, `a`). Two optional parameters, **mutually
exclusive** (both: 400, `for_route and for_waypoint cannot be used together`; a value that is no id: 400
`invalid for_route`), add the relation of each outing to the document: `for_route` (a c2c route id) or `for_waypoint`
(a c2c waypoint id). A merged document answers as the one it was merged into, and what is associated or linked to either
id counts.

An **unknown** id (no such document, another type, empty) is no reference: the answer is the one without the parameter
(no `relation`), and the span of `date` is that of a listing without (31 days, 400 `invalid date` beyond, unless `w` is
given): the 366 days are for a reference that exists. **Without** the parameters nothing changes: same SQL, answers and
cache keys.

**Relations.** Every item gets `relation`: `route`, `summit` or `nearby`, the first that applies:

| Item | `route` | `summit` | `nearby` |
| --- | --- | --- | --- |
| partner outing | one of its `routes[].id` is a partner route that **is** the route (below), `for_route` only; the item has `match: {document_id, title, score}` (the c2c route, `title` in `pl`, the best score if several of its routes match) | it is linked (`partner_outing_waypoints`, merged waypoints followed) to a waypoint of the reference: in **any role** for `for_waypoint`, only **as a `summit`** for `for_route` (the waypoints associated to a route include its parkings and huts, which outings that never went to the route start from) | the others the listing selects |
| c2c outing | it is associated to the route, `for_route` only (the associations of a merged route count); no `match` | it is associated to a route whose main waypoint is a waypoint of the reference or that is associated to one (as `w`; an outing is never associated to a waypoint itself) | the others the listing selects |

The waypoints of the reference are, for `for_waypoint`, the waypoint and the ids merged into it, and for `for_route`
the main waypoint of the route and the waypoints associated to it (as `GET /partner-routes?r=`). A partner route **is**
the route when `GET /partner-routes?r=<route>` gives it: same matcher, thresholds and tie rule
([The match](#get-partner-routes)), with every stored route linked to those waypoints taken into account whatever the
`date`, `act` and `sources` of the listing, so that what the route is does not change with the window. For
`for_waypoint` there is no `route` relation and the matcher does not run.

**Selection.** The answer is the union of:

1. what the listing selects without a reference: `bbox`, `a`, `region`, `w` (not applied to what follows),
2. the **partner outings linked to a waypoint of the reference** (as above), and
3. for `for_route`, the **partner outings that name a partner route that is the route** (the containment of
   `[{"id": ...}]` in `partner_outings.routes`, same source), linked to a waypoint or not.

Parts 2 and 3 are returned **wherever they are**: a long route can leave the radius of the page. The other filters
(`date`, `act`, `trat`, `steep`, `sources`) apply to the three parts; c2c outings are only selected by part 1 (a c2c
outing of the route far from the `bbox` is not added). **Without `bbox`, `a`, `region` and `w`** the answer is only
parts 2 and 3 (no c2c outing), not the whole date range. The default window stays 14 days.

**Order and paging.** The relation first (`route`, `summit`, `nearby`), then the usual order (`date` desc, `source`,
id), **before** `limit` and `offset`: the outings of the route and of the summit are on the first pages whatever their
date, and `total` counts the union.

**The routes of the answer.** With `for_route` or `for_waypoint` (a known document) the answer also has `routes`: **one
item per partner route named by the partner outings of the page**, as `GET /partner-routes` serves them (without a
`date` window: the route as a whole), so that the UI shows the route cards and attaches each outing to its card by
`routes[0].id`, in **one request**. The cards and the `route` relation agree by construction: they read the same rows
and the same matcher. `routes` is `[]` when no outing of the page names a partner route, and absent without a reference.

**Cost.** A fixed number of extra queries, whatever the page size and the number of outings (a test checks that it
does not grow):

- `for_waypoint`: **+3** (the waypoint, the merges, the linked outings of the date range by
  `partner_outing_waypoints_document_id_idx`); `for_route`: **at most +10** (the route, its waypoints and the merges: 3;
  the matching, as `GET /partner-routes?r=` without a filter: at most 5; the linked outings and those of the matched
  partner routes: 2); then **at most +6** for the routes of the answer (as `GET /partner-routes`).
- The matching of `relation` runs on the distinct partner routes **linked to the waypoints of the reference**; the cards
  are matched on their own summits too, so that a card has the same `match` as in `GET /partner-routes`.
- The matching is **not cached** (the cache key of the answer holds `bbox`, `limit`, `offset`..., so two pages miss
  separately) and reads every route linked to the waypoints whatever the date: caching it by route id is the follow-up.
- The outings of the matched routes are found by `source = ... AND routes @> '[{"id": ...}]'` after the date range (at
  most 366 days of `partner_outings_date_idx`), for at most `MAX_MATCHED_ROUTES` = 50 partner routes, the ones with the
  most outings (the others are not labelled `route`). The GIN index `partner_outings_routes_idx` (`jsonb_path_ops`)
  serves the containment; no test asserts a plan, which depends on the statistics of the table.
- The relation is computed by the query, as the order depends on it before the page is cut: `rel, date DESC, ...`
  **removes the top-N shortcut of the date index** (the selection is computed, then sorted), bounded by the selection
  and the 366 days. The id arrays are inlined for each use: tens of KB for a huge summit.

**For the UI**: one call with the `bbox` (or `a`) of the page plus `for_route` or `for_waypoint` (see
[c2corg/c2c_ui#5550](https://github.com/c2corg/c2c_ui/issues/5550)); items without `relation` count as `nearby`.

## Waypoints of the outings

`guidebook.partner_outing_waypoints` (`PartnerOutingWaypoint`) links a partner outing to the c2c waypoints it goes
through: `(outing_id, document_id, role)` is the key, with a `position` (the order among the places of the role),
the `method` that found the link and its `score`. Both foreign keys cascade (an outing purged by the retention, or a
waypoint deleted, takes its links with it). `role` is `summit`, `start`, `end` or `hut`; `end` and `hut` have no
producer yet (a topo-guide route could give them). `GET /partner-outings` gives each partner item
`waypoints: [{document_id, role, position}]` (`[]` for a c2c outing, whose routes lead to its waypoints; a waypoint
merged into another since, `redirects_to`, is served as that one) and filters with `w=<waypoint id>`: the partner
outings linked to it in any role, and the c2c outings of its routes (its main waypoint, or associated to the route).
`w` is resolved once through the redirects (the old and the new id find the same outings), then the filters are
`= ANY` on indexed columns. With `w` the span of `date` may be 366 days instead of 31, the default window staying 14.

Where the places come from, `HarvestedOuting.places` (`HarvestedPlace`: `role`, `name`, `elevation`, `lon`, `lat`; the
places themselves are not stored):

- skitour.fr gives them all: EVERY entry of `sommets` (the summits and passes of the outing, in the order of the
  listing, those without a name left out) is a `summit`, `depart` is the `start` (its point only).
- The other adapters give none: the job derives them from the hints they fill for the outings without coordinates
  (`places_of`): the summit (`summit_name`, `elevation_max`, with the point when `geom_quality` is `summit`) and the
  start (the point when `geom_quality` is `start`: gulliver, bivouak). So `w=` also finds those, with fewer links.

The rules (`jobs/partner_waypoints.py`), cheap and explainable, the name matching being that of the
[summit hints](#outings-without-coordinates) (`partner_locations.matches`: folded name, altitude within 50 m, country):

| Role | c2c waypoint | Method, `score` |
| --- | --- | --- |
| `summit` | `summit` or `pass`, not redirected, of the same folded name and altitude (50 m); with a point: the one within 500 m of it | `name_geom`, the distance in metres |
| `summit` | several within 500 m: the nearest one if within 300 m, else none | `geom`, the distance |
| `summit` | no point: the name alone, when exactly one waypoint has it | `name`, no score |
| `summit` | no point, several of that name: the only one within 20 km of the start of the outing | `name_geom`, the distance to the start |
| `summit` | a `rock_climbing` (`ice_climbing`) outing with a start and no summit found: the nearest `climbing_outdoor` or `summit` (`waterfall`) within 300 m of the start, the crag gulliver.it locates its routes at | `geom`, the distance |
| `start` | the nearest `access` waypoint within 300 m of the point, not redirected | `geom`, the distance |
| any | a link made by hand | `manual`: never replaced nor deleted |

A place that matches nothing leaves no link: no guess.

**Re-reads.** Each run reads the last `OVERLAP_DAYS` days again, overwriting the outings, so the places are tri-state,
as the routes: `places` None (the default) = not read, the stored links stay; `()` or a list = read, the non-manual
links of the outing are REPLACED by the ones found (a summit removed loses its link, a better match moves it). The
skitour.fr adapter returns `()` for an outing without `sommets` and `depart`. The links are written in the same
transaction as the outings (`_store`).

**Cost.** What a place matches is cached in `partner_lookups` under the source, as the summit hints are
(`link:summit:<folded name>|<altitude>|<country>`, `link:start:<lon>,<lat>`; misses too, expiring with the other
lookups, `partners.lookup_retention_days`), so a run that reads again an outing with the same places (skitour.fr: every
15 minutes) makes no scan and no geography query; a changed place is another key. The price is the delay of the summit
hints: a waypoint created, retitled or redirected in c2c is seen after the cached match expires. Several uncached
summits share one scan (`partner_locations._candidates`).

The places are not stored (`summit_name` is not either), so the outings are linked as the runs read them; the older
ones are linked by the [backfill](#backfill-temporary), or when a run reads them again.

## Waypoints of the routes

`guidebook.partner_route_waypoints` (`PartnerRouteWaypoint`) links a partner route to the c2c waypoints it leads to, as
`partner_outing_waypoints` does for the outings: `(route_id, document_id, role)` is the key, with a `position`, the
`method` and a `score`; both foreign keys cascade. The roles and the matching rules are those of
[the outings](#waypoints-of-the-outings), and one more method, `outing`. `GET /partner-routes` finds the routes of a
waypoint by these links (`w`, `r`, any role) and gives each route `waypoints: [{document_id, title, role, method,
score}]`, the summits first, then by position (a merged waypoint served as the one it was merged into, once per role,
by the surest method).

Two producers (`jobs/partner_routes.py` `link_route_waypoints`), in the transaction of the outings:

- **the places the site gives of the route** (`facts.start`, `facts.summits`): found as the places of an outing are
  (`partner_waypoints.resolve_links`: a `start` is the nearest `access` waypoint within 300 m, `geom`; a `summit` is
  matched by its name, altitude and point: `name`, `geom`, `name_geom`; same lookup cache). Replaced each time the route is
  read with facts: a place the site no longer gives loses its link; a read without facts changes nothing;
- **the outings that followed the route alone** (`outing`): the links of those outings (`partner_outing_waypoints`)
  are the route's, derived in SQL for the routes of each run (and for all of them when the outings are purged, which
  removes what only a purged outing gave), `position` the lowest and `score` the **number of outings
  that agree**. An outing of **several routes** gives none: it does not say which of its topos reaches which of its
  summits, and a wrong summit would give the matcher the wrong competing routes (a wrong route next to the conditions of
  a ski tour is worse than none). The price: a topo only ever named by outings of several topos has no `outing` link; its
  own places (the `start` of a skitour.fr topo) still link it.

A link of the first kind wins over the same waypoint and role found by the second. The `manual` links are never replaced
nor deleted (the hook for a future moderation surface). A route is linked as soon as one of its outings is stored; the
routes the outings named before the table are linked by `make fill-partner-routes`.

## Backfill (temporary)

The older outings are imported by `jobs/backfill_partner_outings.py`
([c2corg/v6_api#2763](https://github.com/c2corg/v6_api/issues/2763), deleted once the history is in). A step reads a few
pages of a source's older listings with the adapter's own code and stores them with the harvest's `_store`, so a
backfilled outing has what a harvested one has: its `routes`, its `partner_outing_waypoints` (same matcher, same
`partner_lookups`) and its `gpx_url`. Then the GPX files of the source (skitour.fr, gulliver.it) are read, newest
outings first, `PARTNERS_BACKFILL_TRACKS` at a time (50), 5 s apart: the harvest's tracks phase (3 files a run) could
not catch up. bivouak reads a detail page per card (its topo is only there): 2 pages and 60 detail pages a step.
The routes of a backfilled outing get their [facts](#facts-of-a-route) the same way as a harvested one: gulliver.it reads
its route pages in the step (40 requests a step, shared between route pages and reports), and a skitour.fr step also reads one page of the topos into the lookup cache
(an outing whose topo is not cached yet has no facts until the harvest or a later step reads it again).

**Production only, opt-in.** Nothing runs unless `PARTNERS_BACKFILL_SOURCES` (`all` or a list) is set in the
environment of the scheduler: set it on the workers VM only, next to `SKITOUR_API_KEY`, then restart the scheduler;
unset it when every source is `done` and, for skitour and gulliver, its `routes.done` is true too (the routes walk is
separate). The route details wait in `partner_lookups`, which the harvest purges after its retention: if a routes walk
is interrupted for longer, `--reset` it. A run starts no new source after 25 minutes, and the next run begins with the source whose last step is the oldest, so a slow source (bivouak: 10 minutes a step) never starves the others when a run goes over the interval (the scheduler skips a tick while a run is going). `PARTNERS_BACKFILL_EVERY_MINUTES` (30), `PARTNERS_BACKFILL_FLOOR`,
`PARTNERS_BACKFILL_TRACKS` and `PARTNERS_BACKFILL_TRACKS_INTERVAL_SECONDS` tune it.

**Floor** (the oldest outing date imported). By default the start of the season 8 seasons ago for skitour.fr and
gulliver.it (2019-09-01 in December 2026), 5 for the others (2022-09-01); `PARTNERS_BACKFILL_FLOOR`, when set, is the
floor of every source. When it is lower than the one of a walk's last step (`floor` of its state), a skitour.fr or
gulliver.it walk goes on to it, also when it was `done`: skitour.fr reads the older seasons from where it stopped;
gulliver.it starts over from the first route, since the route pages it passed dropped their older reports. The reports
already stored are not asked again: that is about 40 000 requests for the route pages, plus about one for each older
report (roughly 27 000 estimated for the 3 seasons), so about 5 weeks at the default settings (an estimate, not
measured). The other walks need `--reset`.

**Warning:** a step run with a `--floor` temporarily later than the stored one (`floor` of the state) stores it, and the
next normal step, whose floor is lower, restarts gulliver.it's walk from the first route.

**Routes of the outings stored before the table** (`jobs/backfill_partner_routes.py`, tracking issue
[#2958](https://github.com/c2corg/v6_api/issues/2958); an alternative to `make fill-partner-routes`, which reads
nothing from the sites). After the steps of skitour.fr and gulliver.it (the sources that give route facts), a routes
step runs, resumable (`guidebook.backfill_partner_states`, row `routes-<source>`): first *fetch* the route details the
site still owes (the pages of `/api/topos`, 10 a step, then the page of each gulliver.it route (`/?p=<id>`) an outing
names and the lookup cache lacks, 30 a step (60 requests with the redirects), ascending id; a route with no answer is skipped, three in a row stop the
step), into the lookup cache (`topo:<id>`, `route:<id>`); then *store*: replay the stored outings of the source, 500 a
step, through `store_routes` with those facts, so the rows of `partner_routes` get their facts, their waypoint links
(the places of the route) and the links derived from the outings. Idempotent (the upsert merges). The bivouak.net and
gipfelbuch.ch routes have no facts to read: `make fill-partner-routes` writes them. `PARTNERS_BACKFILL_ROUTES` (or
`--routes N`) sets the requests a step, 0 only replays what is cached.

**State.** `GET /partner-outings/backfill` (public, read only): per source the walk (`status`, `cursor`, `done`,
`steps`, `last_run_at`, `detail`) and what it stored: `outings`, `with_routes` / `routes_unread`, `with_waypoints`,
`with_gpx`, `tracks`, `tracks_pending`, and for skitour and gulliver `routes`: `named` by the outings, `stored`
and `with_facts` in `partner_routes`, with the walk of the routes step. The same in `backfill_partners.py --status`; the raw rows are in
`guidebook.backfill_partner_states`.

## Local demo

Fixture mode runs the real job and the real adapters on recorded answers of the partner sites, so the whole chain
works offline. The fixtures are real recordings: 30 skitour.fr outings (2026-11-25) and 40 gulliver.it reports
(2026-11-27, every activity, 32 with the start point of their route, mostly in Piedmont and the Aosta valley, 7 with a
GPX link; texts redacted, authors pseudonymised). Both sources end `ok` on the first run. When the job runs, the dates
are shifted as if the fixtures were recorded today: the newest outings are dated yesterday. A second run of the same day asks gulliver for other
routes than the recording holds: it ends `degraded` (`3 lookups failed`), as expected offline.

With the dev stack of the README (`scripts/sandbox-up.sh`, or the dev container, with the anonymized dev
database): the sources are on by default and `config/env.dev` already has `partners_transport="fixtures"` and
`partners_allow_synthetic="true"` (the demo fixtures are real recordings now; the flag only matters for a synthetic
set).

```bash
# in the app container (docker compose ... exec app bash), from the repository
make CONFIG=config/env.devcontainer load-env   # only if the ini files predate the partners settings
uv run alembic upgrade head                    # creates the partner tables (setup.sh already does it)
make harvest-partners                          # runs the job once: skitour.fr and gulliver.it fixtures
make serve                                     # API on :6543 (already running after sandbox-up.sh)
```

`make harvest-partners` runs the enabled sources now, due or not (`harvest.runner.harvest_now`). It needs
`harvest.partners.enabled` (it exits with a message otherwise; `--force` overrides). It logs a lot of SQL; the last
lines tell the status of each source
(`Partner source skitour: degraded (10 upserted)`). Then:

```bash
curl -s 'localhost:6543/partner-outings' | python3 -m json.tool | head -60
curl -s 'localhost:6543/partner-outings?act=skitouring'
curl -s 'localhost:6543/partner-outings?steep=true'                 # ski rating 4.1+ (or global D-+)
curl -s 'localhost:6543/partner-outings?sources=gulliver'
curl -s 'localhost:6543/partner-outings?a=14409'                    # the Vanoise range of the demo database
curl -s 'localhost:6543/partner-outings?date=2026-06-18,2026-07-18&sources=c2c'   # the c2c outings of the demo database
curl -s 'localhost:6543/partner-outings/sources' | python3 -m json.tool
curl -s 'localhost:6543/health'                                      # "harvest": {"partners.skitour": {...}, ...}
```

Notes:

- The answer is `{total, items, sources}`. An item is shaped as a c2c outing where the fields are the same, so that a
  client shows both alike: `type` (`o`), `title`, `date_start`, `date_end`, `activities`, `geometry` (`geom`, GeoJSON in
  EPSG:3857, and its `quality`), `author` (`{user_id, name}` for a c2c outing). A partner outing is no document: it has
  no `document_id` (`id`, `<source>:<id on the source>`, identifies it), its `author` is `{name}` on the partner site,
  and `source` and `url` tell its site and page. `date` (the last day) stays for the lists. The default window is the
  last 14 days. The anonymized database has no recent c2c outings (the newest are months old), so the default window
  shows partner rows only: ask for an old window with `date=<from>,<to>` (31 days at most, 366 with `w`) to see c2c
  rows, and `sources=c2c` or `sources=skitour,gulliver` to select a side.
- The fixture coordinates fall in real areas of the demo database: the `areas` of each item are filled
  (country, department, range). Rows without a point (or outside any area) have `areas: []`.
- Run the job again whenever you like: it is idempotent (upsert), and shifts the dates to the current day.
  `make run-background-jobs` starts the scheduler: its harvest tick re-harvests each source every
  `partners.interval_minutes`.
- The answers are cached twice: 120 s in Redis and 120 s by the clients (`Cache-Control: max-age=120`), so a new
  harvest can take about 4 minutes to show: wait, or flush with `make flush-redis` (and reload without cache).
- Another port (the main API already uses 6543): `C2C_API_CONFIG=development.ini uv run uvicorn c2corg_api.asgi:app --port 6544`.

The UI (c2c_ui checkout, Node 22):

```bash
C2C_BACKEND=localhost npm run serve     # http://localhost:8080/metaskirando
```

### The same demo as a test

`c2corg_api/tests/jobs/test_partner_outings_e2e.py` runs the demo offline on the test database: the job with the
real adapters on the fixtures, test areas around the fixture points, c2c outings next to them, then `GET
/partner-outings`, `/partner-outings/sources` and `/health` with the filters.

```bash
uv run pytest c2corg_api/tests/jobs/test_partner_outings_e2e.py
```

## Partner API changes: recording and live checks

The partner adapters (`c2corg_api/partners/sources/`) read the JSON of third
party sites that can change without notice. Tests never call those sites: they
replay fixtures (`c2corg_api/tests/partners/fixtures/<source>/`, see the README
there). Two tools tell a maintainer when a partner changed its API, and let
them refresh the fixtures. Run them from a machine that reaches the sites.

### Re-recording the fixtures

```
python -m c2corg_api.partners record <source> [--out DIR] [--since YYYY-MM-DD]
```

`<source>` is `skitour`, `gulliver`, `bivouak`, `gipfelbuch`, `skitourenportal` or `onice`. The command runs the real adapter with
the real transport, through a `RecordingTransport`, and writes into
`<out>/<source>/` (default: the tests fixtures directory):

- the response files and `manifest.json` (`synthetic: false`, `recorded_at`
  today). The number of days asked from skitour (`j`) is not recorded, so the
  fixtures fit any `since`;
- `shape.json`: the shape (keys and value types) of every recorded JSON file,
  keyed by file name. `shapes` compares with it.

Payloads are trimmed before they are written, by an **allow-list**: only the
paths an adapter lists in its `REQUIRED_PATHS` are kept, everything else is
dropped, and lists are cut to 30 items (also the objects keyed by ids: a
`*` in a path stands for any key, `*.ID` for gulliver's `{"350636": {...}}`;
an HTML adapter cuts its lists with `RECORD_LIMITS`, selector -> number kept).
No real partner free text reaches a fixture, whatever new fields the site adds:
the texts an adapter does not read are dropped (skitour `recit`, `photos`...),
and the texts it reads to store them (`HarvestedOuting.texts`: gulliver
`content`, `meta.access`, `meta.obs`...) are listed in `REDACT_PATHS` (JSON) or
`REDACT_SELECTORS` (HTML): the recorder replaces each of them by a placeholder,
`[text 491 chars]`. The authors are pseudonymised (`PSEUDONYMISE_PATHS`). Of the
gulliver tracks only the GPX link (`tracks[].guid`) is kept. An HTML fragment
inside a JSON answer (gulliver's front page) is declared in `EMBEDDED_HTML` and
trimmed like a page. `test_fixtures_licence.py` checks the committed files: a
free-text key holds placeholders only. Secrets come from the environment
(`SKITOUR_API_KEY`) and are never written.

The recording is made aside and installed only when it succeeded: a blocked or
down site leaves the existing fixtures untouched. Review `git diff`, run the
tests, and commit. The synthetic fixtures of M1 are replaced this way, from a
machine the sites do not block.

### Sources that publish HTML (bivouak.net)

An adapter of an HTML site reads the page through CSS selectors (BeautifulSoup, `c2corg_api/partners/htmlparse.py`),
never by position, and declares them in `REQUIRED_SELECTORS` (endpoint -> selectors), next to the (empty)
`REQUIRED_PATHS`. They have the same two roles: the recorder keeps of a page only the elements they match (with their
ancestors' bare tags, no media, script or other text: the narratives of the reports never reach a fixture), and
`shapes` / the live test check that each selector that matched in the fixtures still matches. The endpoint of a URL is
its last path segment without extension and without an id (`sortie-30061-x.html` is `sortie`).
The elements holding a partner user's identity (author name and profile link) are listed in `PSEUDONYMISE_SELECTORS`:
the recorder replaces their text and the last segment of their link by `user1`, `user2`... (stable within a recording),
as `PSEUDONYMISE_PATHS` does for JSON, and `test_fixtures_licence.py` fails on any other value in a real recording.
An RSS feed is read the same way (CSS selectors such as `item > guid`) and recorded as `.xml`, trimmed to its
selectors like a page.

bivouak.net: one list per sport (`liste_des_sorties.php?id_sport=1|2|8|4|16`: ski, hiking, snowshoeing, mountain
biking, paragliding; `data-sport` of a card is a bit mask, an outing can have several), then the detail page of an outing
for its coordinates (`data-lat`, `data-lng` of the map): at most 10 new detail pages per run, the sports taking turns,
each answer kept in the lookup cache (`sortie:<id>`). Outings over the cap keep the massif (`region`), the country and the
summit named in the title, and are located by the job. `robots.txt` asks the crawlers for 10 s between two requests: the
adapter waits that long.

The site also publishes an RSS feed of its last 50 outings, all sports together (`rss/outings/outings.rss`, UTF-8,
linked from every page; no feed per sport). An item has the link (the outing id), the title, the author's name, the
date, a single sport (`<category>`: `Ski de Rando`, `Rando / Trail`, `VTT`, `Parapente`...) and an excerpt with a photo; no massif, elevation, height difference, rating, position or GPX. It seems rebuilt
once a day (`lastBuildDate` still 04:04 at 15:20 on 2026-11-27), and 50 items span two months, three quarters of them paragliding
in autumn. So it does not replace the lists (it lacks most fields, and would hold back an outing until the next
rebuild): it is read first, as a change detector. The cursor keeps the ids of the last feed; the lists are read only
for the sports of the items new in the feed and the sports whose lists still had outings waiting for their detail page.
Every list is read on the first run, when the feed fails or is empty, when it has nothing in common with the last one
(outings may have come and gone), when a sport has a name the adapter does not know, and when the last full read is
`LIST_MAX_AGE` (3 h) old, which catches the reports published since the last rebuild. A run with nothing new makes one
request instead of five: about 140 requests a day (96 feeds, 8 full reads) instead of 480, detail pages aside; at most
1 + 5 + 10 = 16 requests, about 2.7 minutes.

A recording of bivouak keeps the first 3 cards of each list and the first 10 items of the feed (`RECORD_LIMITS`): the
first turns of the detail pages, which is what the tests need.

### skitourenportal.eu (HTML)

The Tourenforum of Austria (Salzburg, Oberösterreich, Niederösterreich, Kärnten, Steiermark): no API, so
`sources/skitourenportal.py` reads the five portal pages (`/salzburg`...: a table of the latest tours, 16 per page,
`?page=N`) with BeautifulSoup and CSS selectors (`c2corg_api/partners/htmlparse.py`), at most 2 pages per state and one
request per 3 s. `robots.txt` allows everything. The rows have no activity (all are `skitouring`), rating or
elevation: only title, date, author, region and link.

- **Position.** DATA_SOURCES said there were no coordinates: the table has none, but the map of each portal page lists
  a marker (latitude, longitude) per tour in an inline script. It is read when there is one (`geom_quality='route'`:
  a point of the tour, not known more precisely); a marker is also looked up on the pages of the other states. A tour
  without marker keeps `region`, `country='AT'` and, when the title ends with an elevation (`Spielmann 3027`,
  `Hochkönig 2941 m`), `summit_name` and `elevation_max`, for the job to resolve. The tour pages hold no more
  (photos, narrative, comments; `/beitrag/<id>` answers 500, `/<state>/beitrag/<id>` is the portal page again).
- **Regions to areas.** `c2corg_api/partners/regions/skitourenportal.json` maps each region text to its c2c area
  (`area_ids`: the Bundesland, `admin_limits`; `range_ids`: the ranges covering at least 15% of it) and country;
  `partners/region_map.py` (`lookup(source, text)`) reads it, ignoring case, accents and ae/oe/ue spellings. It covers
  the 5 regions of the site, nothing else (Tirol, Vorarlberg, Wien and Burgenland are not on it); the ids were read
  in the demo database on 2026-11-25, and the file's `coverage` block says how. Skitour massifs and gipfelbuch region
  codes get their own `regions/<source>.json`.
- **HTML contract.** As for bivouak.net (see "Sources that publish HTML"): `REQUIRED_SELECTORS` (the same for the 5
  portal pages: rows, title and author cells, the marker script, the next link) is the allow-list of a recording and
  the contract `shapes` and the live test check; the authors are real names, so `PSEUDONYMISE_SELECTORS` records them
  as `user1`, `user2`... (name and profile link).
- **Terms.** `/informationen` gives no licence for third parties (it only lets the avalanche services reuse the photos,
  with the source). We reuse no photo or text: title, date, author, region, position and the link, with the credit.
  Ask the Tourenforum before enabling it (see Production notes).

### on-ice.it (HTML)

The reports of [on-ice.it](http://www.on-ice.it/onice/), an old Italian PHP community site (`sources/onice.py`).

- **Pages.** One list of the latest reports of every type, newest submitted first (`onice_reports.php?type=0`, 60
  rows a page: date, title, region, height difference, author), the second page (`&u=0&start=60`) only while the
  list is new to us (a full first page whose oldest report of the period was never looked up). Then the detail page
  of each new report (`onice_view_report.php?type=<type>&id=<id>`): elevation of the arrival (`Quota arrivo`, MTB
  `Quota massima`), grade (`Difficoltà`), exposure (`Esposizione...`) and the free texts. At most 15 detail pages per
  run, the newest first, each kept in the lookup cache (`report:<type>-<id>`); the others keep what the list gives
  (`detail_deferred` in `last_skipped`) until a next run. 2 s between requests, 17 at most (about 35 s a run). The
  ids are per type: the external id is `<type>-<id>`.
- **Activities.** From the type of the report: 1 Scialpinismo `skitouring` (the Blachère grade, MS/BS/OS and their
  `A` variants, gives the ski ratings, OS is steep), 2 Escursionismo `hiking`, 3 Roccia `rock_climbing`, 4 Ghiaccio
  e misto `mountain_climbing` (`ice_climbing` when the title names an ice fall: `cascata`, `ice fall`,
  `candela`), 6 MTB `mountain_biking`. Types 5 and 7 list nothing (`unmapped_activity:<type>` if they ever do).
  The other grades (`E`, `TD- / 6b`, `III / S2`) are kept in `rating_raw`.
- **Location.** No coordinates and no GPX anywhere on the site. An outing has the hints of
  [Outings without coordinates](#outings-without-coordinates): `summit_name` (the head of the title, before a comma
  or a dash, without its elevation), `elevation_max`, `region` (an Italian region, or `Svizzera`, `Francia`...)
  and `country` (`IT` for the Italian regions, `CH`, `FR`...; none for `Altro`). An unmatched summit falls back to
  the region table (below), then to the country.
- **Regions to areas.** c2c has no area for the Italian regions: its Italian `admin_limits` are the 110 provinces
  (2011 borders: 109 `Provincia di ...` and `Valle d'Aosta`). `partners/regions/onice.json` maps each of the 20
  Italian regions to the list of its provinces, the first (hand-picked: the province of its main mountains, Lombardia
  -> Sondrio, Piemonte -> Torino...) giving the `area_centroid` position; `Svizzera`, `Francia`... are country-only
  entries (no `area_ids`); `Altro` is in no table. The ids were read in the dev database on 2026-11-27, the file's
  `coverage` block says how.
- **Texts.** `Commento` (narrative), `Condizioni`, `Valutazione itinerario`, `Rischio valanghe` (conditions),
  `Neve prevalente`, `Altra neve` (snow), `Partenza`, `Rifugio di appoggio` (access), `Attrezzatura consigliata`
  (equipment) go to `texts`, redacted in a recording (`REDACT_SELECTORS`). The author row of a detail page is never
  read: the site keeps the author's e-mail in an HTML comment there (a test checks that no fixture holds an e-mail).
- **Quirks.** Plain `http` only (https fails). The pages are ISO-8859-1 with some UTF-8 bytes in fields (`30Â°`):
  the adapter decodes them itself (UTF-8, else Windows-1252, then the mojibake of a field) and a recording is written
  in UTF-8. The markup is loose (text after `</html>`): `html.parser` copes. An unknown id answers HTTP 200 with a PHP
  `Fatal error`: no `td.report-title`, the report is taken for gone (`detail_gone`, cached). The rows of a detail
  page depend on its type, so `REQUIRED_SELECTORS` reads them through one selector (any of the labels read), plus
  the rows every type has (grade, comment).
- **Terms.** No `robots.txt` (404), no licence statement, no RSS. We show title, date, author, region and the link,
  with the credit; ask the site before enabling it.



```
python -m c2corg_api.partners shapes <source> [--offline] [--fixtures DIR]
```

Runs the adapter live (nothing is written) and prints the differences between
the shapes of the answers and the `shape.json` of the fixtures, one line per
path: `+ path: type` added, `- path` removed, `~ path: old -> new` retyped.
Only what the adapter reads can make it fail: each adapter declares
`REQUIRED_PATHS` (every path it reads, also the allow-list of the recorder; `OPTIONAL_PATHS`, same shape, for what only some answers have, e.g. the grades of a route by activity: never "missing", only a type change fails) (endpoint -> JSON paths, `[]` for list items, for example
`sorties: [].sommets[].latlon`). Fields the adapter does not read are ignored on both sides (the
same allow-list trims the live answers), so a new field of the site is not
reported: the adapter does not use it. A required path under an empty list of the sample is
listed as `unchecked`.

`--offline` replays the fixtures instead of calling the site: a self-check
that needs no network and no key.

| Exit code | Meaning |
|---|---|
| 0 | every field the adapter reads is still there |
| 1 | a required path is missing or retyped, or the adapter cannot parse the answer: the partner changed its API |
| 2 | the check could not run: site blocked (`401/403/429`, challenge page), down, secret missing, no `shape.json` |

### Live contract tests

```
PARTNER_LIVE=1 uv run pytest -m partner_live c2corg_api/tests/partners
```

`c2corg_api/tests/partners/test_live.py` runs each real adapter against its
real site (one run, within the adapter's request budget) and asserts that every
`REQUIRED_PATHS` entry exists with the type of the fixtures. They are not part
of `make test` or CI: the default options of pytest carry `-m "not
partner_live"` (the later `-m partner_live` replaces it), and without
`PARTNER_LIVE=1` they are skipped. A missing key (`SKITOUR_API_KEY`), a blocked
or unreachable site skips the test with the reason: that is availability, not a
contract change. Use `-rs` to see the reasons.

### What the sandbox reaches (2026-11-24)

| Source | From the dev sandbox | `record` / `shapes` / live test |
|---|---|---|
| skitour.fr | no key, so exit 2 / skip "disabled: SKITOUR_API_KEY not set"; unreachable from the dev container ("down") | needs `SKITOUR_API_KEY` |
| gulliver.it | Cloudflare challenge (403) from cloud addresses: "blocked", exit 2 / skip; reachable from a home connection with the camptocamp User-Agent (2026-12-24) | `record` makes up to 112 requests, 2 s apart (about 4 min) |
| bivouak.net | reachable | `record` makes up to 16 requests, 10 s apart |
| gipfelbuch.ch | reachable (robots.txt allows all) | `record` makes up to 17 requests, 2 s apart |
| skitourenportal.eu | reachable, without `www` (recorded 2026-11-25) | no key |
| on-ice.it | reachable over plain `http` (recorded 2026-11-27) | `record` makes up to 17 requests, 2 s apart |

Run them from a workstation or from production infrastructure; in the sandbox
they only report why they could not run.

## Production notes

- **Contact the partners first.** Both sites are reused for the benefit of their communities: tell skitour.fr and
  gulliver.it what we do, with the credit and link shown on every row, and get their agreement (and the API key
  for skitour.fr); switch a source off in production while its agreement is missing. The credit of each row is `credit` in the answer.
- **User agent.** The job identifies itself: `camptocamp.org partner-index (+https://www.camptocamp.org)`. Keep it,
  so that the partners can recognize, throttle or contact us.
- **Gulliver access.** The source reads the public pages of the site: the mobile API it used before answers 403
  since December 2026. The terms of the site ("Contributi e proprietà") allow reuse only with prior permission: ask
  before enabling it. Ask also for an access to their new API (`gulliver-internal/v1`, which needs a secret), or to
  allowlist our egress address or user agent if the site blocks us. Never try to bypass a block or a challenge.
- **Rate limits.** Each adapter declares its politeness (`rate` in `partners/sources/*.py`): a minimum delay between
  requests and a budget of requests per run (skitour: 1.1 s, 10 requests; gulliver: 2 s, 112 requests; bivouak: 10 s, 16 requests; gipfelbuch: 2 s, 18 requests; on-ice.it: 2 s, 17 requests). A spent budget
  makes the run `down`.
- **Enabling.** All the sources are on by default (`harvest_partners_enabled="true"`, `partners_transport="http"`).
  Switch one off with `harvest_partners_<name>_enabled="false"` (or all with `harvest_partners_enabled="false"`) while
  an agreement is missing, and put `SKITOUR_API_KEY` in the environment of the background-jobs container: without it
  skitour stays `disabled`.
- **Monitoring.** `/health` lists each source under `harvest` (`partners.skitour: {sources, failing, last_run}`)
  without ever failing the check; look at
  `/partner-outings/sources` (`status_detail`, `last_success_at`, `last_skipped`) when a source is not `ok`.
- **Fixtures.** Every source has a real recording now (`manifest.json` says `synthetic: false`); the edge cases a
  recording lacks are in separate synthetic directories (`skitour_synthetic`, `gulliver_synthetic`), used by the
  adapter tests only.

## gipfelbuch.ch

The "Verhältnisse" (conditions reports) of Switzerland, Austria, Germany, Italy and France: one listing page
(`/verhaeltnisse/uebersicht`, about 66 reports of every activity, newest first; the old `/gipfelbuch/verhaeltnisse`
URL redirects there, and the `src_conditions_type` filter is not a GET parameter, so every activity comes back).

- **Activities.** Read from the label of the activity icon (`Skitour`, `Wanderung`, ...). Mapped: skitour and
  freeride to `skitouring`, schneeschuhtour to `snowshoeing`, wanderung to `hiking`, klettertour to `rock_climbing`,
  eisklettern to `ice_climbing`, klettersteig to `via_ferrata`, hochtour to `mountain_climbing`, bike to
  `mountain_biking`. Canyoning, "Anderer Routentyp" and reports without a route type are counted in
  `last_skipped` as `unmapped_activity:<code>`.
- **Location.** The listing has no coordinates: only the summit name and altitude (`Regenflüeli (1582m)`), the region
  (`CH - Zentralschweiz`) and the country. The adapter gives them as `summit_name`, `elevation_max`, `region` and
  `country` (`CH`, `AT`, `DE`, `IT`, `FR`, `LI`). The page of a report holds a map element with WGS 84 `data-lat` /
  `data-lon` (the point of the route's summit, entered by the contributors). It is read once per summit and kept in
  `partner_lookups` (`summit:<name>_<altitude>`), at most 15 new summits per run (`summit_lookup_deferred` in `last_skipped`
  counts the rest, which come on the next runs; `lookup_failed` the pages that answered 5xx or did not answer); such
  outings get `geom_quality = 'summit'`. The others keep the hints for the job's resolver
  ([Outings without coordinates](#outings-without-coordinates)): `summit_match`, else their country.
- **Parsing.** By labelled element (`REQUIRED_SELECTORS`, via `htmlparse`), never by position.

## gulliver.it

The trip reports ("gite") of the site, every activity, read from its public pages (`sources/gulliver.py` has the
details). The mobile API used before (`wp-json/gulliver/mobile/*`) answers 403 since December 2026, and its successor
(`gulliver-internal/v1`) needs a secret we do not have. A report keeps the id it had, so the stored outings are updated
in place.

- **Discovery.** The home page fragments `front_page/comments?sorting=id` (the 50 reports posted last) and
  `sorting=date` (about 115, by the date of the outing). Each report not in `partner_lookups` (`report:<id>`) has its
  page read, newest first, at most 80 a run: author, activity, region, texts, GPX track, route. A report
  that leaves both fragments before it is read is only found by the [backfill](#backfill-temporary).
- **Re-readings.** A report is read again 1.5, 3, 8 and 25 days after its first reading (`REREAD_AFTER_DAYS`), for
  an edit of its author or a GPX track added later, in what the new reports leave of the 80. Their schedule is the
  cursor of the source (`partner_sources.cursor`, `rereads`), so it outlasts the front page. Several re-readings
  missed during an outage are caught up by one. A run that fails partway (`blocked`...) commits the reports it read
  but not the cursor: the cache entry keeps the time of the first reading (`first_read`), and the next run that finds
  the report on a fragment schedules it, unless the last re-reading is past. Reports first read before this are not
  re-read.
- **Date and link.** Both are those of the page of the report (its "Condividi" link), not of the link it was asked
  by: a date its author corrected still answers under the old link, so it is picked up at the next re-reading (a
  fragment listing another link does not read the report again by itself). The recording has one: a report listed on
  2026-11-27, dated the day before by its page, read a month later.
- **Older reports.** No list goes back in time: the page of a route lists all its reports. The backfill walks the
  route page of every route of the sitemaps (about 40 000, by slug; the list of slugs is read once and cached as
  `sitemap:routes`) and asks for each report from the floor that is not stored yet, alone: the report URL with the
  header `X-Request-Type: fetch`, as the route page does when a report is unfolded, answers its texts, snow line and
  GPX track only. Both kinds of address are read from the site's answers: one outside `https://www.gulliver.it` is not
  asked, and a redirect is followed only on the same host over https (counted in the budget). A step makes 40 requests, route pages and reports together, so it reads fewer routes where there is
  more to read: about five weeks at a step every 30 minutes for 5 seasons (some 25 000 to 30 000 reports besides the
  routes, estimated; an earlier [floor](#backfill-temporary) adds its own). A
  route with more reports than a step can read is resumed (`route`, `below` in the cursor). A route page or report
  that does not answer is skipped, not asked again: the step ends `degraded` (`route_unread`, `report_unread`, both
  also `lookup_failed`), and 3 in a row make it `down`, the cursor kept.
- **Summit.** A title in the Gulliver order, `Giradili (Punta) – Wolfgang Gullich`, gives `summit_name` = `Punta Giradili`
  (the head put right, `places.reversed_summit`; none for `Falesia (...)` or `Cialma (la)...`), which the job resolves
  with the top altitude of the route when it has one ([Outings without coordinates](#outings-without-coordinates)).
  Outings harvested before keep their links until the report is read again.
- **Routes.** The page of a route (the link of a report without its date and id) gives the title, region, start point
  (`geom_quality = 'start'`) and `place_start`, and a table of fields that depend on the activity, read under the keys
  of the old API: altitudes (`alt_start`, `alt_top`, `alt` for a crag, a via ferrata, an ice fall; 0 is "unknown"),
  `drop`, `drop_approach`, `len_km` / `len_m`, `exposure` and the grades (`grade_skimo`, `grade_skisteep`,
  `grade_hike`, `grade_snowshoe`, `grade_mtb_up/down/single`, `grade_mountain`, `grade_climb_max/min/req`,
  `grade_ferrata`, `grade_iceclimb`, `grade_iceclimb_mixte`, `grade_engage`). The portage height of a MTB route is not
  read: no route has one. They
  become the [facts](#facts-of-a-route) of the route (`gulliver.route_facts`): the mountain, climbing, ferrata, ice,
  mixed and engagement grades are c2c's scales, the hiking (CAI `T/E/EE`), snowshoe and MTB (`MC+/BC/S0`) ones stay in
  `grades_raw`; a route that is not a ski one gives its outing that grade as `rating_raw` (`MC+/BC/S0`). A cached
  route of an older version (`v` < 2, no facts) is read again while the budget allows, and used as it is until then. At
  most 30 new routes a run, those of the ski reports first; each kept in `partner_lookups` (`route:<id>`, the
  extracted fields only). A report whose route is not known yet keeps the title and region of its own page, and is
  completed by a later run.
- **Budget.** 2 fragments + 80 reports + 30 routes = 112 requests, 2 s apart, at most (about 4 min); a run in the
  steady state makes a handful (the lookups are cached).
- **Activities** (`data-code` of the icon of a page): `skimo` and `skisteep` (steep: `true`) to `skitouring`, `snowshoe` to `snowshoeing`,
  `hike` to `hiking`, `climb` and `crag` to `rock_climbing`, `mountain` to `mountain_climbing`, `iceclimb` to
  `ice_climbing`, `ferrata` to `via_ferrata`, `mtb` to `mountain_biking`. `cycle` (road cycling) and `skinord` (Nordic
  skiing) have no c2c activity: `unmapped_activity:<code>` in `last_skipped`.
- **Grades.** `grade_skimo` is a Blachère grade (`MS`, `BS`, `OS`, `A` suffix: `rating_system = 'blachere'`, `OS` is
  steep); `grade_skisteep` a c2c-like ski rating (`4.1`: `c2c_ski`, steep from 4.1). The exposure is Italian
  (`Nord-Est`...; `Varie`, `Tutte`: none). The snow line ("Quota neve") is `snow.line_m`; the snow qualities
  (`Polverosa`...) are texts (`texts.snow`).
- **Region and country.** `<region> - <district>` (`Valle d'Aosta - AO`); the country is `FR` for a region ending
  with `(FR)` (and so on), else `IT`. For Italy the district is the province code: `partners/regions/gulliver.json`
  holds the 20 regions (as on-ice.it's table) and the 110 province codes (plus `SU`, Sud Sardegna, as the old
  provinces it covers), so a report without route coordinates gets the centroid of its province (`area_centroid`),
  or of its region when the code is unknown. Foreign regions are not in it (the country only).
- **GPX.** The first track of a report ("Traccia GPX" on its page, found by that label: a text may hold a link too)
  is `gpx_url` when it is an `https` link to a `.gpx` file on gulliver.it. The files are public, but hold personal data (times, heart rate) and fall under the terms of the site.

## GPX tracks

The points of the GPX file of a partner outing (`gpx_url`), stored in `guidebook.partner_tracks` and served as a
GeoJSON Feature. Only the sources whose adapter declares a licence for their tracks (`TRACK_LICENCE`) have them:
gulliver.it and skitour.fr, `CC BY-NC-ND` for both (shown as-is, with the author and the site as credit). The GPX
files of skitour.fr are personal data of their authors, under the licence the site gives them (skitour.fr/api: personal
data CC BY-NC-ND, topo-guide data CC BY-SA): they are stored and served like gulliver's, credited, linked and never
modified beyond the display simplification below. The listing carries the link (`gpx`, `/sorties/gpx/<id>.gpx`, only
when the author attached a file: about a quarter of the outings); the file is public, the key is never sent to it.

- **A second phase of a run** (`jobs/partner_tracks.py`): after the outings of a source are stored, at most
  `partners.tracks_per_run` files (3) are read, **newest outings first** (date, then id, descending), one every
  `partners.tracks_interval_seconds` (10 s at least), with a transport and a request budget of their own: the JSON
  harvest never waits for them, and a failing file never changes the status of the source. Its counts are in the
  harvest summary of the run (`tracks: {ok, failed, invalid}`).
- **Failures.** A file the site fails to serve (5xx, timeout) is `failed`, and tried again after 1, 2, 4 hours, 4 times
  at most. A file that is not a usable GPX (404, not XML, too big, no line, a DTD or entities) is `invalid`, and read
  again only when the outing links to another file. A file read OK is read **once more**, a day or more after the first
  read, while its outing is under 7 days old (`REREAD_DAYS`; a site may replace the file at the same link, skitour.fr
  keeps `/sorties/gpx/<id>.gpx`): the new content replaces the points. After that (or once it was read twice), a changed
  link is the only reason to read an outing again. A redirect to the same host over https is followed (3 hops at most);
  each hop waits the interval between two requests and counts in the budget of the run, a redirect elsewhere makes the
  file `invalid` (`HTTP 30x`). A block (403, challenge) stops the phase for the run.
- **Personal data.** The GPX files of the users hold times, heart rates, device and author names. The reader
  (`partners/gpx.py`, defusedxml: no DTD, no entity, no external reference; at most 5 MB, read in a stream and cut
  beyond; at most 200 000 points) keeps the longitude and latitude of the points of the tracks and routes only; the
  waypoints, the times, the extensions and the metadata are never stored. Elevations are not stored (2D, as the c2c
  geometries). The points are not kept once the outing stops linking to the file: each run of the phase (also when it is
  off, `partners.tracks_per_run=0`) deletes the track of an outing whose `gpx_url` is now empty, and erases the points
  of a track read from another file than the current link until the new file is read (the API serves nothing meanwhile).
- **Big files.** The limit (5 MiB, one cap for every source) makes a bigger file `invalid` (`too large`), not tried
  again. skitour.fr authors attach exports with a time and a heart rate for each point: a real file of 5.2 MB is under
  the limit by 40 kB. Raise `gpx.MAX_BYTES` if the `invalid` files of skitour turn out to be common
  (`partner_tracks.detail`).
- **Size.** A track of more than 2000 points is simplified (Douglas-Peucker, the tolerance doubled from 2 m until it
  fits; `simplified: true`). This reduces the display size only: the licence allows no derivative work, so the
  original file stays linked (`gpx_url`) and credited.
- **Storage.** `partner_tracks` (one row per outing, `source` + `external_id`, deleted with its outing): `geom`
  (MULTILINESTRING, EPSG:3857), `point_count` (the points of the file), `simplified`, `gpx_url` (the file read),
  `status` (`ok`, `failed`, `invalid`), `detail`, `attempts`, `last_attempt_at`, `fetched_at`.
- **API.** The items of `GET /partner-outings` have `has_track` (a stored track); `GET /partner-outings/{id}/track`
  (`id` as in the listing, `gulliver:350592`) answers the Feature, `Cache-Control: public, max-age=3600`, or 404:

  ```json
  {"type": "Feature", "id": "gulliver:350592",
   "geometry": {"type": "MultiLineString", "coordinates": [[[8.325, 46.155], ...]]},
   "properties": {"source": "gulliver", "url": "https://www.gulliver.it/itinerari/.../350592/",
                  "gpx_url": "https://www.gulliver.it/wp-content/uploads/2026/11/AnelloBorgateMontecrestese.gpx",
                  "author": "user12", "attribution": "© user12 / gulliver.it — CC BY-NC-ND",
                  "licence": "CC BY-NC-ND", "point_count": 60, "simplified": false}}
  ```

- **Fixtures.** `fixtures/gulliver_tracks/` and `fixtures/skitour_tracks/` (`synthetic: true`) hold made-up GPX files at
  the links of the three newest reports (outings) with a GPX of the recording, so the demo shows tracks (with
  `partners_allow_synthetic="true"`, as in `env.dev`); real files of the users are never committed. Without that
  directory, or with synthetic fixtures not allowed, fixture mode has no track phase.
- **Backfill.** Nothing more is needed to read the tracks of older outings: each run takes the newest outings
  without a track, so the older ones come as the budget allows (or with a bigger `partners.tracks_per_run` for a
  while). The backfill of the outings themselves is [c2corg/v6_api#2763](https://github.com/c2corg/v6_api/issues/2763).
