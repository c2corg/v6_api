# Link suggestions (draft)

The names of waypoints and routes written in the texts of the documents but not linked, suggested to the moderators
as `[[waypoints/ID|name]]` links. Step 1, the analysis, is the prototype of
[scripts/link-suggestions](../scripts/link-suggestions/README.md); this page drafts step 2: computing them on the
site and showing them to the moderators. Nothing of it is built yet.

## What there is to show

On production, 158 000 suggestions in 55 000 documents (median 2 a document; 1 500 documents have 10 or more, one 713):
routes 124 000, waypoints 26 000, articles 5 500, books 2 800. Decided with the moderators:

- not in the outings nor in the accident reports: they are their authors';
- the villages and the access points are suggested, and so are the documents already associated;
- one suggestion per locale and target: the first mention.

Two levels of confidence, from the precision measured by hand:

| Level | Groups | Suggestions | Precision |
| --- | --- | ---: | ---: |
| High | associated or within 10 km, full name; route title alone | 139 800 | 71/71 |
| To check | single document of that name within 30 km; short name of an associated document | 18 600 | 42/47 |

158 000 is far too many for one list worked through by hand: the design gives a one-click apply, filters to work
by region, and leaves room for showing them in the editor to every contributor (see [Open questions](#open-questions)).

## Overview

```
nightly job (jobs/link_suggestions.py, link_suggestions.enabled)
  -> c2corg_api/linksuggest: index of the titles, capitalization rates, matching (the prototype, with tests)
  -> guidebook.link_suggestions (replaced at each run) + guidebook.dismissed_link_suggestions (kept)
  -> GET  /documents/link-suggestions            list, filters, counts
     POST /documents/link-suggestions/apply      write the links: a new version by the moderator
     POST /documents/link-suggestions/dismiss    hide one for good
  -> UI: tab "Missing links" of /moderation (topoguide moderators)
```

## Computing them

- **Code.** `probe.py` becomes a package `c2corg_api/linksuggest` (no change to the rules), with unit tests built
  from the cases of the hand labels (`glacier des Diablons`, `Plan Torette`, `Aiguille du Midi`...). The probe script
  then only calls it, to measure again after a change of the rules.
- **Job.** A nightly job of the scheduler, like the link checker: `link_suggestions.enabled` (off by default),
  about 18 minutes on production. It replaces the rows of `guidebook.link_suggestions` in one transaction, so that
  the list never shows half a run.
- **Freshness.** Each row keeps the version of its locale. A locale edited since the run has its suggestions hidden
  (the list joins `documents_locales.version`) until the next night: no analysis when saving, which would need the
  index (150 000 names) in each API process.

### Tables

`guidebook.link_suggestions`, one row per locale and target:

| Column | |
| --- | --- |
| `id` | serial, for apply and dismiss |
| `document_id`, `lang`, `document_locale_id`, `locale_version` | the locale, and its version at the run |
| `field` | the text: `description`, `remarks`... |
| `start`, `end`, `matched` | where the name is written, as written |
| `target_id`, `target_type` | the document to link (`w` or `r`) |
| `mode`, `variant`, `distance_km`, `associated` | why: shown to the moderator |
| `level` | `high` or `check` |

`guidebook.dismissed_link_suggestions`: `document_id`, `lang`, `target_id`, `dismissed_by`, `dismissed_at`, primary
key on the first three, as `dismissed_image_duplicates`. A dismissed pair is never suggested again, whatever the
text becomes.

## API

All for the moderators (`permission_check('moderator')`), in `views/link_suggestions.py`, listed in
`web/document_actions.py` next to `/documents/broken-links`.

- `GET /documents/link-suggestions?offset&limit&level&type&lang&area&document_id`: one entry per document, its
  suggestions inside (title, type, langs, and per suggestion: excerpt, target with its title and type, why); the
  total; the counts per level (the badge of the tab). `area`: the documents of that area (`area_associations`),
  for the moderators who work on their region. Order: high level first, then the documents with the most
  suggestions.
- `POST /documents/link-suggestions/apply` `{ids: [...]}`: writes the links of these suggestions, grouped by
  locale: each name becomes `[[waypoints/ID|name as written]]` (`routes/ID` for a route), then one new version per
  document by the moderator, with the comment `Internal links added` (`update_version`, as a user's edit: the
  history shows it, and it can be reverted). Refused, per suggestion, when the locale changed since the run and the
  text at `start` is no longer `matched`: the answer says which ones.
- `POST /documents/link-suggestions/dismiss` `{ids: [...]}`.

## UI

A tab "Missing links" in `/moderation`, for the topoguide moderators, built as "Broken links"
(`src/views/moderation/BrokenLinks.vue`, `ModeratorService`):

- Filters: level (high by default), document type, language, area.
- One box per document: its title (link to the document), its langs, and one line per suggestion: the excerpt with
  the name highlighted, the target (icon, title, link), why (`associated`, `3.2 km`, `short name`), and two buttons:
  **Apply** and **Dismiss**. In the box: **Apply all** and **Edit** (the editor of the document).
- After an apply, the box shows the new version (link to the diff) instead of the applied lines.

## Delivery

1. API: package, tables (alembic migration), job, `GET`, `dismiss`; the job off in production.
2. UI: the tab, read only and dismiss; run the job once on production, the moderators try it on their region.
3. API and UI: apply, one and all.
4. Depending on the answers below: the editor, the automatic links.

## Open questions

- **Apply from the list, or only through the editor?** The draft applies from the list: a new version by the
  moderator, which they don't review in the editor first. The excerpt shows the context; a wrong one is reverted
  from the history.
- **Automatic links for the most certain group?** "Associated document, full name" is 79 000 suggestions with
  24/24 correct: a bot account could write them, document by document, with a clear comment, at a few hundred a day
  so that the watch lists are not flooded. That is a decision for the community more than a technical one.
- **In the editor, for every contributor?** The routes and waypoints are collaborative: a panel of the editor
  could show the suggestions of the locale being edited, a click writes the link. It spreads the work beyond the
  moderators; it needs the suggestions of the locale at edit time (the nightly ones, or an endpoint that runs the
  matching on one text).
- **Only the first mention?** A long route text names the same hut in its approach and its descent; the draft
  links the first only, as the guides of the site usually do.
