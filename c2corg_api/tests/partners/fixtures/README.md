# Partner fixtures

Each partner source has a directory `fixtures/<source>/` read by
`FixtureTransport` (`c2corg_api/partners/transport.py`). Tests and the local
demo (`transport=fixtures`) never touch the network.

## Layout

```
fixtures/<source>/manifest.json
fixtures/<source>/<endpoint>_<distinguishing params>.<json|html|xml>
```

File names are snake case: `sorties_j2_c1_l200.json`, `routes_id57949.json`,
`verhaeltnisse.html`.

`manifest.json`:

```json
{"source": "gulliver", "recorded_at": "2026-11-27", "synthetic": false,
 "note": "Report and route pages of the live site",
 "entries": [{"url": "https://www.gulliver.it/wp-json/gulliver/front_page/comments",
              "params": {"sorting": "id"}, "status": 200,
              "content_type": "application/json", "file": "comments_sortingid.json"}]}
```

Matching: same scheme, host and path, and every param of the entry (compared
as strings) present in the request. The matching entry with the most params
wins, so an entry without params is a fallback for that path; on a tie, the
first one. No match
raises `SourceDown('no fixture for ...')`, so a test fails loudly. The entry
`status` is honoured and classified like a live response: an entry with
`"status": 403` (and a Cloudflare body) simulates a block, `503` a down site.

## The `synthetic` flag

`"synthetic": true` means the files were written by hand from the documented
field lists (DATA_SOURCES.md 1.2 and 1.3), because the site could not be
reached when the fixtures were made. A synthetic fixture proves that the
adapter parses the documented format, not that the live format is the same.
Re-record it with `python -m c2corg_api.partners record <source>` from a
machine that reaches the site (recorded manifests have `"synthetic": false`
and the recording date), then review the diff and run `python -m
c2corg_api.partners shapes` to see what changed.

## Network status (design section 2, 2026-11-24)

| Source | From the dev sandbox | Fixtures in M1 |
|---|---|---|
| skitour.fr | reachable with an API key (`cle` header, `SKITOUR_API_KEY`) | recorded 2026-11-25 (`skitour/`, `synthetic: false`) |
| gulliver.it | 403 Cloudflare "Just a moment..." JS challenge from cloud addresses; reachable from a home connection (camptocamp User-Agent) | public pages recorded 2026-12-24 (`gulliver/`, trimmed to the selectors, texts redacted, authors pseudonymised) + `gulliver_synthetic/` |
| gipfelbuch.ch | reachable | recorded 2026-11-25 (HTML, trimmed to the selectors of the adapter) |
| bivouak.net | reachable | lists and detail pages recorded 2026-11-25, RSS feed 2026-11-27 (HTML and RSS, trimmed to the selectors of the adapter, 3 cards per list and 10 feed items: `RECORD_LIMITS`) |
| skitourenportal.eu | reachable without `www` | recorded 2026-11-25 (HTML, trimmed to the selectors, authors pseudonymised) |
| on-ice.it | reachable over plain `http` only (https fails), ISO-8859-1 pages | recorded 2026-11-27 (HTML, trimmed to the selectors, texts redacted, authors pseudonymised; written in UTF-8) |
| api.camptocamp.org | reachable | not needed |

Never commit an API key or a cookie in a fixture.

No partner free text either (comments, narratives, conditions, access notes, photos,
tracks): a fixture only holds the paths the adapter reads (`REQUIRED_PATHS`), and the
texts it reads (to store them, never to serve them) are replaced by placeholders,
`[text 491 chars]` (`REDACT_PATHS`, `REDACT_SELECTORS`). The recorder enforces it, and
`test_fixtures_have_no_free_text` checks the committed files.
Fixture mode refuses a `synthetic: true` manifest unless `partners.allow_synthetic` is true (dev only).

## Real recordings of error answers

`skitour_no_key/` and `skitour_bad_key/` (`synthetic: false`) are curl
recordings of what skitour.fr answers to a request without a key, or with a
rejected one: HTTP 200 and `{"ERROR": "NO API KEY"}` / `{"ERROR": "INVALID API
KEY"}` instead of a list. `SkitourAdapter` turns them into `SourceBlocked`
(status `blocked`, detail `skitour API error: <message>`). They are separate
directories so that `record skitour` never overwrites them.

## skitour: real recording and synthetic edge cases

`skitour/` is a real recording (2026-11-25, `python -m c2corg_api.partners record
skitour`, 1 request, trimmed to `REQUIRED_PATHS`: no `recit`, `cond`, `photos`,
`participants`, `encoded`; of the GPX file of an outing only its link, `gpx`; the `cle` header is never recorded). Real format:
every value is a string, `date` an epoch at 00:00 Paris time, coordinates
`lat`/`lng`, the start point `depart`, `sommets` may be missing or null (the ids of the summits and of the start are
not read, so not kept).
The author pseudos are replaced by `user1`, `user2`... (`PSEUDONYMISE_PATHS`); the titles are what the adapter reads.

`skitour_synthetic/` (`synthetic: true`, note starts with `SYNTHETIC EDGE CASES`)
is hand-written in the same format for what the recording does not hold: broken
items, odd dates, HTML entities, invalid coordinates, ties, paging. It is only
used by `tests/partners/test_skitour.py`; it is not a recording, never re-record it.

## HTML fixtures (bivouak)

`fixtures/bivouak/` holds HTML pages, trimmed by `htmlparse.trim` to what `REQUIRED_SELECTORS` match: no excerpt, no
photo, no script. The authors (`PSEUDONYMISE_SELECTORS`: name and profile link) are replaced by `user1`, `user2`...
(the HTML counterpart of `PSEUDONYMISE_PATHS`). `shape.json` lists, per file, the selectors that matched. The recording was made once (15 requests,
10 s apart, with the camptocamp User-Agent; robots.txt allows these paths) and parsed offline. One file,
`sortie_30886.html`, comes from a copy of the page saved during the same session (the first recording stopped on an
untitled outing: the adapter was fixed to give it a title and its detail page was then added by hand, trimmed the same
way). `record bivouak --since 2026-02-15` is how to refresh them; a recording from a later day has other outings, so the
assertions of `test_bivouak.py` on counts and ids change with it.

## gulliver: real recording and synthetic edge cases

`gulliver/` holds real pages of the site, trimmed to `REQUIRED_SELECTORS`: the pages of 40 reports and of 30 of their
routes (2 listed reports kept on each), read on 2026-12-24. The reports are among those of a recording of the mobile API the adapter used before (2026-11-27,
the `recorded_at` of the manifest; that API answers 403 since December 2026), and the two front page fragments
(`comments_sortingid.json`, `comments_sortingdate.json`) were rebuilt from the report links of that recording. The
authors are `user1`, `user2`..., the free texts `[text N chars]`. `python -m c2corg_api.partners record gulliver`
refreshes them with the reports of the day, so the assertions of `test_gulliver.py` and of the end-to-end test on counts
and ids change with it. A recording drops the `data-id` of the block of a report, which a report asked alone is checked
against: the test adds it back. `challenge_403.html` is a Cloudflare page kept by hand for the block tests (also used by
the bivouak tests).

The eight `route_id<id>.html` are route pages of every kind of activity (MTB, hiking, climbing, mountaineering, via
ferrata, ice...), trimmed the same way, for the fields a ski route does not have. They are not in the manifest:
`test_gulliver.py` reads them directly.

`gulliver_synthetic/` (`synthetic: true`, note starts with `SYNTHETIC EDGE CASES`) is hand-written in the same format
for what the recording does not hold: a steep grade, a removed route and report, unsafe GPX links, a page that is not a
report, a failing route, an unmapped activity, an old link. It is only used by `tests/partners/test_gulliver.py`; never
re-record it.

## skitour_tracks: synthetic GPX files

`skitour_tracks/` (`synthetic: true`) is the same for skitour.fr: made-up loops at the GPX links
(`https://skitour.fr/sorties/gpx/<id>.gpx`) of the three newest outings with a GPX of the `skitour/` recording, one of
them with a fake author, time and heart rate. The real files of the authors are never committed.

## gulliver_tracks: synthetic GPX files

`gulliver_tracks/` (`synthetic: true`) is read by the track phase in fixture mode (`<source>_tracks/`): made-up GPX
loops at the GPX links of the three newest reports with a GPX of the `gulliver/` recording, one of them with a fake
time, heart rate and author (the reader must drop them). Real GPX files of the users are never committed: they hold
personal data (times, heart rates).
