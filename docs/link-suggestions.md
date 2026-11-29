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

## Generic words

A text often names a waypoint by a generic word: `Du parking, suivre...`, `monter au refuge`, `jusqu'au col`. When the
document has **exactly one associated waypoint of that kind**, the word most likely means it: suggested as
`Du [[waypoints/ID|parking]]`, to the moderators (never automatic). Prototype:
[scripts/link-suggestions/generic.py](../scripts/link-suggestions/generic.py).

- The word with a definite article or a preposition with one (`le`, `du`, `au`, `depuis le`, `dal`, `desde el`,
  `vom`, `the`...), in the language of the text: parking, refuge or cabane, sommet, col, lac, abri or bivouac (and
  their Italian, Spanish, Catalan, German and English words).
- Not when another one follows (`du parking de la gare`, `le col suivant`, `du refuge Elisabetta`), when a place of
  the same kind is named in the 250 characters before (`le lac de Ciomfu. Traverser l'exutoire du lac`), when the
  waypoint is already linked, or when its name is written in the text (the name is suggested instead).
- Not `sommet` in a route: it is the route's own summit, which its title already shows (decided with the
  moderators); kept in the other documents.
- The first mention per locale and kind.

On production (precision by hand, 12 per kind, before the rule of the place named before: its 4 errors were all of
that kind and are gone, as are 4 of the 53 right ones):

| Kind | Suggestions | Precision |
| --- | ---: | ---: |
| parking | 3 900 | 12/12 |
| refuge, cabane | 2 600 | 12/12 |
| sommet (not in the routes) | 120 | 12/12 (in routes) |
| col | 1 300 | 9/12, then 15/16 on a new sample |
| lac | 200 | 11/12 |
| abri, bivouac | 40 | |

In all: 8 100 suggestions in 6 300 documents. No other generic word (site, village, gare, gîte...): decided with
the moderators.

## Overview

```
job every 10 minutes: the texts to analyse again only (jobs/link_suggestions.py, link_suggestions.enabled)
  + a full run weekly: the capitalization rates, a safety net, and after a change of the rules
  -> c2corg_api/linksuggest: index of the titles, capitalization rates, matching (the prototype, with tests)
  -> guidebook.link_suggestions (per locale) + link_suggestion_state (what was analysed)
     + dismissed_link_suggestions (kept)
  -> GET  /documents/link-suggestions            list, filters, counts
     POST /documents/link-suggestions/apply      write the links: a new version by the moderator
     POST /documents/link-suggestions/dismiss    hide one for good
  -> UI: tab "Missing links" of /moderation (topoguide moderators)
```

## Computing them

- **Code.** `probe.py` becomes a package `c2corg_api/linksuggest` (no change to the rules), with unit tests built
  from the cases of the hand labels (`glacier des Diablons`, `Plan Torette`, `Aiguille du Midi`...). The probe script
  then only calls it, to measure again after a change of the rules.
- **Incremental.** Only the texts whose suggestions may have changed are analysed again, by a job of the
  scheduler every 10 minutes (`link_suggestions.enabled`, off by default): a few hundred locales a day are edited, a
  run takes the time of loading the index (about 15 s for 150 000 names) and seconds of matching. The suggestions of
  a text depend on the text, and on the other documents: the names, places and associations of its targets. So a
  locale is analysed again when:
  - **it was edited**: its version differs from the one analysed (`link_suggestion_state`, below), or it is new.
    An apply is an edit too: the next run finds the links written and drops these suggestions;
  - **a document it could link changed**: a waypoint or route created, its title or place changed (its document or
    locale version differs from the one indexed), merged or deleted. Every suggestion is within 30 km of its target
    (or of a document associated with it), so only the texts of the documents within 30 km of the old and new place,
    and of those associated with it, are concerned, plus the documents without geometry (articles, books: 4 100
    locales). A name now shared changes the targets of the other documents of that name: their surroundings too;
  - **an association of its document changed**: `association_log`, since the last run.
- **Weekly full run.** All the texts (18 minutes on production): the capitalization rates are a statistic of all the
  texts, which drifts slowly, stored for the incremental runs; it also catches what the incremental runs would miss,
  and is the way to apply a change of the rules.
- **Each run in one transaction**, per locale: the list never shows half of the suggestions of a text.

### Tables

`guidebook.link_suggestions`, one row per locale and target:

| Column | |
| --- | --- |
| `id` | serial, for apply and dismiss |
| `document_id`, `lang`, `document_locale_id`, `locale_version` | the locale, and its version analysed |
| `field` | the text: `description`, `remarks`... |
| `start`, `end`, `matched` | where the name is written, as written |
| `target_id`, `target_type` | the document to link (`w` or `r`) |
| `mode`, `variant`, `distance_km`, `associated` | why: shown to the moderator |
| `level` | `high` or `check` |

`guidebook.link_suggestion_state`: what the last runs analysed, to find what changed since: per locale analysed
(`document_locale_id`, `version`, even without suggestion), and per indexed target (`document_id`, its document
version and the versions of its locales, its point). The capitalization rates in
`guidebook.link_suggestion_cap_rates` (`key`, `rate`), from the weekly run.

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
  history shows it, and it can be reverted). Refused, per suggestion, when the locale changed since its analysis and the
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
4. The automatic links, once their group is validated (below).
5. The editor (how: to be determined).

## Decisions

- **Apply from the list: yes.** A new version by the moderator, without going through the editor; the excerpt
  shows the context, a wrong one is reverted from the history.
- **Automatic links: yes, for a group of very high certainty, validated by the moderators on a sample of 50.** The
  candidate group: a document **directly** associated, its **full name**, written **capitalized**: 56 000
  suggestions (routes 52 300, waypoints 3 200, books 600, articles 200). The sample to validate:
  50 drawn at random (the document, the excerpt, the link to write, the target). Written by a bot
  account, document by document, with a clear comment, at a few hundred a day so that the watch lists are not
  flooded; reverted from the history like any edit.
- **In the editor, for every contributor: yes, how to be determined.** A panel of the editor could show the
  suggestions of the locale being edited, a click writes the link. It needs the suggestions of the locale at edit
  time (the stored ones, at most 10 minutes old, or an endpoint that runs the matching on one text).
- **Only the first mention: yes.** A document named several times in a locale is linked once, at its first mention
  in the whole text (summary, description, remarks...), as is the practice on the site.
- **The validation of the automatic group:** a private page where the moderators judge the 50 examples (correct,
  wrong, not sure, with a comment); each one's verdicts are saved for all to see, and only they can change them.
  Result: 50/50 correct (one reviewer).
