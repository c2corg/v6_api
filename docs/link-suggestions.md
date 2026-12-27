# Link suggestions (draft)

The names of waypoints and routes written in the texts of the documents but not linked, suggested to the moderators
as `[[waypoints/ID|name]]` links. The analysis started as a prototype
([scripts/link-suggestions](../scripts/link-suggestions/README.md), which now calls the package); this page plans
the rest ([plan](#plan)): computing them on the site (step 1, built, switched off), showing them to the moderators
(step 2, designed), then helping in the editor (step 3, built, in review). Issue:
[c2corg/c2c_ui#5337](https://github.com/c2corg/c2c_ui/issues/5337).

## What there is to show

On production, 158 000 suggestions in 55 000 documents (median 2 a document; 1 500 documents have 10 or more, one 713):
routes 124 000, waypoints 26 000, articles 5 500, books 2 800. Decided with the moderators:

- not in the outings, the accident reports nor the personal articles: they are their authors' (the personal
  articles: 2 200 suggestions in 309 of them, out of the counts below);
- not in the profiles of the users either, public or not: neither their texts analysed nor links to them suggested,
  and their links in the texts left alone (a profile linked twice is not suggested for removal: 127 such suggestions on
  the production copy before);
- the villages and the access points are suggested, and so are the documents already associated;
- a name written in lower case more often than not in all the texts is a word of every day (`neige`, `chemin`): not
  suggested, unless the mention itself is capitalized within a sentence, the name has two significant words or more and
  its document is associated or within 10 km (`l'Escalier croulant`, which most outings write `l'escalier croulant`);
- one suggestion per locale and target, on the mention chosen as in [Which mention](#which-mention-gets-the-link).

Two levels of confidence, from the precision measured by hand:

| Level | Groups | Suggestions | Precision |
| --- | --- | ---: | ---: |
| High | associated or within 10 km, full name; route title alone | 139 800 | 71/71 |
| To check | single document of that name within 30 km; short name of an associated document | 18 600 | 42/47 |

158 000 is far too many for one list worked through by hand: the design gives a one-click apply, filters to work
by region, and then shows them in the editor to every contributor (see the [plan](#plan)).

## Generic words

A text often names a waypoint by a generic word: `Du parking, suivre...`, `monter au refuge`, `jusqu'au col`. When the
document has **exactly one associated waypoint of that kind**, the word most likely means it: suggested as
`Du [[waypoints/ID|parking]]`, to the moderators (never automatic). Implemented in
`c2corg_api/linksuggest/analyse.py` (the prototype script `generic.py` is in the history of the branch).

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

## Duplicate links and the choice of the mention

Measured on the production copy with [mentions.py](../scripts/link-suggestions/mentions.py).

### The same document linked several times

In the routes, waypoints, articles, books and areas, **3 800 cases of a document linked more than once in the same
text** (one locale), 5 000 links too many, in 2 000 documents (outings: 271 more, out of scope). Most are not
mistakes:

| Kind | Cases | Links too many | Documents | What to do |
| --- | ---: | ---: | ---: | --- |
| In pitch lines (`L#`), lists, tables: each row read alone (the routes of a sector, the pitch crossing a route) | 1 370 | 1 950 | 830 | nothing: not reported |
| Same words, same field, plain text (median 700 characters apart) | 1 120 | 1 300 | 610 | **remove** the links after the one kept |
| Same words, in different fields (description and remarks...) | 330 | 390 | 240 | **remove**, as above (one link per document) |
| Different words (`Moskito`, `Moskitos`; `Refuge de Vens`, `Refuge de Rabuons`) | 1 000 | 1 330 | 650 | **check**: a variant of the name, or a wrong link |

Tables are rare (25 route and waypoint descriptions have one): a line with two links, whose `|` look like columns, is
not one. A first count took them for tables; the numbers above are corrected.

Among the different words to a waypoint or route, 51 of 790 are the name of another document associated or within
10 km: probably a wrong link (`Versant W` and `Col des Écrins`, both to the route, the second meant the col). Those
are suggested to **retarget** to that document; the others are treated as the same words. Only the links to a
waypoint or a route are retargeted: a link to an image, an outing or a personal article named as a waypoint is the
contributor's choice (written twice in plain text, its second link is still suggested for removal).

The fix: the link kept is chosen as below; the others become their plain words (`[[routes/123|Tout va mal]]` ->
`Tout va mal`), a new version by the moderator, as an apply. The same job finds them (a scan of the links of the
locales it analyses, no matching): `link_suggestions` gets an `action`, `add` (the missing links), `remove` (a link
too many) or `retarget` (a link to another document), and the same apply, dismiss, decisions and measures. On the
list: a filter by action.

### Which mention gets the link

Where contributors wrote a link to a waypoint or route whose name is also written elsewhere in the text as plain
words (3 250 cases), the link is on the first mention in 72 % of them. The share of mentions linked, by kind:

| Mention | Linked |
| --- | ---: |
| In a pitch line (`L#`) | 62 % |
| In plain text or a list | 58 % |
| In a heading | **28 %** |
| In the summary | 53 % (description 58 %) |
| In parentheses | 45 % (58 % outside) |
| Route with its waypoint prefix / route title / full name / short name | 95 / 63 / 50 / **26 %** |

Rules tried, the mention they choose compared with the contributors' one:

| Rule | Same mention |
| --- | ---: |
| The first | 72 % |
| The first not in the summary | 74 % |
| The first not in a heading | 76 % |
| **The first not in a heading nor in the summary** | **77 %** |
| The first capitalized, not in parentheses, with the longest name | 72 % (no gain) |

The other 23 % are a choice of the writer: the link where the place is used ("faire 4 rappels dans [[Sensodyne]]",
the access) rather than where it is first named. No rule found picks them.

Contributors also link the same document again in another section (`## Descente`) in 26 % of these cases. One link
per section would find 79 % of their links, but propose twice as many (64 % written by them, against 77 %).

Is a route linked at each of its mentions? Counting the mentions outside the headings and the summary, for the
documents named twice or more:

| Target | Cases | Mentions linked | Every mention linked | Exactly one linked |
| --- | ---: | ---: | ---: | ---: |
| Route | 1 570 | 64 % | 39 % | 51 % |
| Waypoint | 1 220 | 50 % | 22 % | 70 % |

Routes are linked again more often than waypoints (their pitch lines and lists name the routes they cross), but half
of the time once only: a link at each mention of a route would add as many links that contributors did not write
(64 % of them written, against 82 % for one link). Not consistent enough: one link for routes too.

Decided:

- **One link per document** (per locale and target), routes included.
- **Not in a heading nor in the summary when possible**: on the first mention outside them; on the first mention in
  them only when the name is nowhere else.
- **Never in a quote nor in code** (inline, an indented block, or the HTML tags `blockquote`, `pre` and `code`): these
  words are quoted, or shown as they are written. The alert banners (`!!`) are read as the rest of the text.
- **The moderator sees every mention** of the target in the line of the suggestion and can move the link to another
  one in a click (`corrected`, with the position): the decisions then measure which mention moderators prefer, and
  the rule is adjusted on that.
- The duplicate links in plain text, in the same field or not, are suggested for removal; those of the tables, pitch
  lines and lists are left alone: each row is read alone, and contributors write them on purpose.

## Plan

Three steps, each useful alone:

1. **The algorithm on the site** (API): the matching as a tested package, the tables, the incremental updates, the
   feedback loop and the quality measures.
2. **The moderators' interface** (UI and API): a tab of the moderation tools, apply, correct, dismiss, edit inline;
   no automatic link at first, the quality measured until it allows some.
3. **Help in the editor** (UI, then API): the suggestions of the text being edited, for every contributor.

## Step 1: the algorithm, its updates and its feedback

### Overview

```
scheduler process (c2corg_api/scripts/jobs/scheduler.py), link_suggestions.enabled, off by default
  every 10 min: incremental run: the locales to analyse again only
  full run:     capitalization rates, every locale: at the first start, when RULES_VERSION changes, monthly
    -> c2corg_api/linksuggest: the names (kept in memory between runs), an index per batch of texts, rules, matching
    -> guidebook.link_suggestions             the open suggestions
       guidebook.link_suggestion_decisions    what became of each one: the feedback
       guidebook.link_suggestion_locales      what was analysed (locale versions)
       guidebook.link_suggestion_targets      what was indexed (signature of each target)
       guidebook.link_suggestion_cap_rates    the everyday words statistic
       guidebook.link_suggestion_key_levels   the level of each name the feedback lowered, at the last run
       guidebook.link_suggestion_runs         a line per run: time, CPU, counts, rules version
```

### Status

Done on the branch `feat/link-suggestions` (switched off by default, `link_suggestions.enabled`):

- the package `c2corg_api/linksuggest` (`names`, `index`, `matching`, `analyse`, `load`, `runs`) and its tests;
- the tables and their migration;
- the job (`c2corg_api/jobs/link_suggestions.py`): on the demo database, a full run takes 76 s (21 355 locales,
  23 141 suggestions), an incremental run without edits 0.4 s;
- the moderators' routes, tag "Link and image checks":

| Route | What |
| --- | --- |
| `GET /documents/link-suggestions` | The suggestions by text, the most first; filters `level`, `rule`, `action`, `doc_type`, `lang`, `area`; the areas of the documents and targets, the ranges of the texts (first page) |
| `GET /documents/link-suggestions/{id}` | Those of a document, with its texts and versions (to edit inline) |
| `POST /documents/link-suggestions/apply` | Write suggestions into a text (step 2): one version of the locale, commented in its language; the rest of the text at its new positions |
| `POST /documents/link-suggestions/dismiss` | Dismiss one (`id`, optional `reason`): the pair is not suggested again |
| `POST /documents/link-suggestions/undo` | Undo a decision of the moderator: a dismissal, or a link applied (a new version, refused unless the text is at the version given) |
| `POST /documents/link-suggestions/name` | Set aside (`block`), lower (`check`), allow (`allow`) a name, or back to the decisions (`null`) |
| `GET /documents/link-suggestions/stats` | Per rule: open suggestions, decisions by outcome, reverts, moderators, `automatic_ready`; the names dismissed; the last runs |


### The package

`probe.py` becomes `c2corg_api/linksuggest` (rules unchanged, `generic.py` included), with unit tests from the hand
labels (`glacier des Diablons`, `Plan Torette`, `Aiguille du Midi`, `du parking de la gare`...). The probe script then
only calls the package, to measure precision and recall again after a change of the rules (`--dsn` of a dump).

Each suggestion gets a **rule**, the group whose quality is measured: `assoc_full`, `assoc_short`,
`assoc_route_title`, `near_full`, `near_route_title`, `far_full`, `prefixed`, `generic_parking`, `generic_hut`,
`generic_pass`, `generic_lake`, `generic_summit`, `generic_shelter`, `climbing_site`; and a **level**, `high` or
`check`.

Two kinds of waypoints are set apart:

- **Never a target**: the virtual waypoints (rarely the place a text means) and the local products. Their names are not
  linked, nor given to a namesake ranked after them, nor used to move a link: a link whose words name one is left as it
  is, neither moved nor removed as a duplicate (`NOT_TARGETS`, `c2corg_api/linksuggest/matching.py`).
- **The climbing sites** (outdoor and indoor) get a rule of their own, `climbing_site`, always `check`: a site is often
  named after the village or the place near it, which a text mostly means.

### Updates

A suggestion depends on its text and on the other documents (the names, places and associations of its targets).
Each incremental run (`c2corg_api/linksuggest/runs.py`) analyses again only:

- **the documents edited or (un)associated** since the last run (`documents_versions` and `association_log`, with 2
  minutes of margin), all their locales, and the documents associated with them (an association changes both ends).
  An apply is an edit too;
- **the texts around a target created, renamed or moved** (its signature differs: type, titles, prefixes, place to
  100 m): the texts where the longest word of one of its old or new titles is written (a regular expression on the
  text fields, any letter the matching folds: é, ś, ł, œ), those with a suggestion about it, and the documents
  associated with it;
- **the texts of a name whose level changed** (below, feedback per name: down to `check`, set aside, put back by a
  moderator), compared with the levels stored at the last run (`link_suggestion_key_levels`): those with a suggestion
  of the name and, for a name set aside before, the texts where the longest word of the name is written (the same
  search; the whole name when no word has 4 letters: `col du lac`). A moderator who sets a name aside or to check
  sees it at once: the endpoint changes its open suggestions and stores the level it applied, so a name set aside then
  put back before a run is still found again. One who puts it back sees it at the next run. A run stores `pending` for
  these names before its batches: one stopped before the end leaves them to the next, which searches their texts.

**The full run** analyses every locale again and counts the capitalization rates (a statistic of all the texts, which
the incremental runs do not update). It runs:

- at the first start (no suggestion yet);
- when the rules changed: `RULES_VERSION` (`c2corg_api/linksuggest/analyse.py`) is raised with a change of the rules,
  the matching or the names that changes the suggestions, and each run records the version it applied; a deploy
  with another version runs a full run, at its first run;
- a month after the last one: a safety net (an edit missed, the capitalization rates drifting slowly).

A full run that does not finish (the process killed, for lack of memory or a deploy, or the run failed) is not
started again before a day (`FULL_RETRY`): it is recorded at its start, as not finished, and a process restarted
meanwhile runs the incremental runs. Without it, a process killed during the full run started it again at each
restart. Only a full run of the same rules counts: new rules (`RULES_VERSION`) start a full run at once.

The job runs in a thread of its own, niced (`NICE`, 10): the scheduler's other jobs first. The niceness only weighs
against the threads of the same container (its cgroup); against the other containers of the host (the syncer), the CPU
shares of the containers decide.

At a start of the job's process, the names are loaded again (7 s) and every target compared with the signatures
stored: the changes made while no process ran are caught then. Each batch of 500 locales is committed: their
suggestions replace the old ones, and what became of the old ones is recorded (below). A suggestion about a document
that does not exist (a dead link in a text) is dropped: the broken links have their own list.

### Measures (production copy, 4 vCPU Xeon 2.3 GHz, one core used)

| What | Time | Memory |
| --- | --- | --- |
| Index of the names (108 900 targets, 151 300 names), with all the places and associations | 11 s | 1.5 GB, 110 MB (1) |
| Loading all the texts (495 800 locales, outings included) | 11 s | +1.4 GB |
| Capitalization rates on them | 10 min 46 s | |
| Matching of all 145 800 locales | 4 min 05 s | |
| One locale | mean 1.7 ms, median 0.8 ms, p99 11 ms, max 0.45 s | |
| 200 edited documents (261 locales), loaded and matched | 0.4 s CPU, 1.5 s | |
| 1 000 edited documents (1 261 locales) | 2.2 s CPU, 2.5 s | |
| A renamed or moved target, all the texts around (6 600 locales on average, 20 drawn) | 28 s CPU | |
| The same, only the texts where one of its names is written (2 locales on average) | 2.6 s CPU (the scan) | |

Edit rate, from the changes feed of production over 11 days of December 2026: 1 490 documents analysed for links
(routes 969, waypoints 389, areas 83, books 35, articles 10), 2 190 versions: **about 130 documents a day**; the
summer is busier (not measured). So:

- **Incremental runs**: about **1 minute of CPU a day**: the edited texts, under a second; the renamed or moved
  targets, 2.6 s each, a few tens a day at most (estimated: the feed does not tell which edits change a title or a
  place). Each run otherwise only reads the versions to compare. The names are **kept in the memory of the scheduler
  process** and updated with the changed targets: reloaded at each run, they would cost 7 s, 144 times a day (17 min).
- **Full run** (first start, rules changed, monthly): **about 15 minutes of CPU** (the capitalization rates 11, the
  matching 4).
- **Memory** (1): the prototype loads every association (2.4 M) and every place (1.1 M), mostly of outings and images;
  only 212 000 associations join two documents analysed or linked. The package loads those only, and reads the texts of
  the full run in batches. In plain dicts and sets, the index of the targets, places and associations took 330 MB:
  the scheduler process grew from 165 MB (its imports) to 514 MB, and was killed for lack of memory on the workers VM
  (1 GB, shared with the syncer), again at each restart. Now the scheduler keeps **the names only**
  (`linksuggest/index.py`, `Names`: the targets of each name, as packed integers): the targets, places and associations
  are read for each batch of 500 texts (`load.batch_index`: the targets named in them and those around them). The
  capitalization rates, too, are read for each batch (the names written in it). A name is suggested only for a target
  of the batch which still has it: one merged, deleted or renamed after the load of the names is left out, and the name
  matched and the place ranked are of the same version. The scheduler process, the job in its
  thread: **219 MB after loading the names, peak 307 MB during the full run, 266 MB after it** (memory Python does not
  hand back), the memory freed handed back to the system (`malloc_trim`) after the full run and the load of the
  names. The full run takes about as long (16 to 22 min on a busy machine): the reads of the batches replace the load
  of the index. Tried without gain: the texts of the capitalization rates read by 500 (9 MB less while counting, the
  peak unchanged, 5 min longer), and 2 malloc arenas (`MALLOC_ARENA_MAX`: the same figures). 165 MB of the process
  are its imports, mostly what the other jobs need (the views, FastAPI, Elasticsearch).
- **The full run in a child process** (`_full_run_in_child` of the job): on production, the scheduler kept what a full
  run took (200 MB before the run of 2026-12-23, 340 MB after, until its restart). A few objects still alive among
  those of the run keep their pages, which neither `gc.collect()` nor `malloc_trim` hand back. The job forks a child
  for the full run, which sends back its names (those of the signatures it stored): the system gets all the rest of
  its memory back when it ends, and its CPU is counted in the run's. Forked, not spawned:
  the child shares the imports of the scheduler (165 MB) instead of loading them again. It makes its own connections
  and ends with `os._exit`: those of the scheduler (the advisory lock, the pool) stay open. A child killed for lack of
  memory is a failed run: the scheduler goes on.
- **Without filter on the names**, a renamed target costs 28 s (6 600 texts within 30 km): the filter is needed.
- **Disk**, measured with the production suggestions in the tables below: **about 115 MB with the indexes**, the
  decisions counted as if every suggestion had been decided (the database is 2 GB without the outings).

**Measured with the package** (`runs.run` on the production copy, same machine): the first full run takes **17 min**
(880 s of CPU: the index, the capitalization rates 11 min, the 145 200 locales analysed and written 4.5 min) and
writes 166 300 suggestions: 146 200 links to add `high` and 18 000 `check` (as the prototype, with the generic words),
2 000 duplicate links to remove, 59 links to retarget. A run without edits after it: under 0.1 s. The tables: 68 MB,
without decisions yet. Peak memory: 494 MB with the first index, 339 MB with a compact one, 311 MB with the names
only (the process, its 165 MB of imports included).

### Tables

`guidebook.link_suggestions`: the open suggestions, one per locale and target (166 600 on production, generic words
included): **40 MB** (22 MB of data, 18 MB of indexes).

| Column | |
| --- | --- |
| `id` | serial, for the API |
| `document_id`, `lang`, `locale_version` | the locale and its version analysed |
| `field`, `start_pos`, `end_pos`, `matched` | where the name is written, as written |
| `key` | the folded name: the per-name feedback |
| `action` | `add` (a missing link), `remove` (a link too many), `retarget` (a link to another document) |
| `target_id` | the document to link (its type from `documents`) |
| `mentions` | the other positions of the same name, to move the link to one of them |
| `rule`, `level` | the group, `high` or `check` |
| `associated`, `distance_km`, `capitalized` | why, shown to the moderator |
| `created_at` | |

Unique on (`document_id`, `lang`, `target_id`); indexes on (`level`, `document_id`), `target_id`, `key`.

`guidebook.link_suggestion_decisions`: what became of each suggestion, **kept forever**: the feedback and the
quality measures. 51 MB if all the 166 600 suggestions were decided.

| Column | |
| --- | --- |
| `id`, `document_id`, `lang`, `target_id` | |
| `key`, `rule`, `level`, `matched`, `excerpt` | the suggestion as it was shown |
| `outcome` | `applied`, `corrected`, `dismissed`, `linked_by_contributor`, `automatic` (later) |
| `corrected_target_id` | `corrected`: the moderator linked another document, or another part of the text |
| `reason` | `dismissed`: `wrong_target`, `not_a_name`, `not_useful` (optional, one click) |
| `user_id`, `decided_at` | null user for `linked_by_contributor` |
| `version_id` | the version written by an apply |
| `reverted_at` | the edit was undone afterwards: the link removed again, or the duplicate removed back |

A partial unique index on (`document_id`, `lang`, `action`, `target_id`) where `outcome = 'dismissed'`: a dismissed
pair is never suggested again, whatever the text becomes. Indexes on `key` and (`rule`, `decided_at`).

The other tables, small:

- `guidebook.link_suggestion_locales` (`document_id`, `lang`, `version`, `analysed_at`): what was analysed, 145 800
  rows, 12 MB.
- `guidebook.link_suggestion_targets` (`document_id`, `signature`: a hash of the titles, prefixes, type and rounded
  place): what was indexed, 108 900 rows, 8 MB.
- `guidebook.link_suggestion_cap_rates` (`key`, `capitalized`, `total`): 48 600 rows, 5 MB.
- `guidebook.link_suggestion_key_overrides` (`key`, `action`: `allow`, `check` or `block`, `user_id`, `set_at`): the
  names a moderator set aside or put back, a few rows.
- `guidebook.link_suggestion_runs` (`started_at`, `kind`, `duration`, `cpu`, `locales`, `added`, `removed`, `error`):
  a few kB a week; the moderators' tab and the monitoring read it.

### The feedback loop

Every decision is a row of `link_suggestion_decisions`, explicit (a moderator) or implicit (the job sees it):

| Outcome | How it is known |
| --- | --- |
| `applied` | Apply in the moderators' tab |
| `corrected` | Apply after changing the target or the linked words |
| `dismissed` | Dismiss, with an optional reason |
| `linked_by_contributor` | the job: the suggestion disappeared because a link to its target is now in the text |
| reverted | the job: a pair `applied` is suggested again in a later version, an `add` unlinked again or a `remove` whose duplicate is back (`reverted_at` set; not suggested again); a `corrected` one when the document suggested comes back and the one linked instead is no more linked |

What the job does with them, at each run:

1. **Per pair** (document, language, action, target): `dismissed` or reverted, never suggested again; `corrected` to
   another document: the one suggested is not suggested again in that text.
2. **Per name** (`key`): with 5 decisions or more on a name, more than half of them dismissed: the name goes down to
   `check`; with 10 or more, 80 % dismissed: it is no longer suggested. Shown in the tab (list of the names set aside,
   with their counts), and a moderator can put one back, or set one aside (`link_suggestion_key_overrides`).
3. **Per rule**: the measures of quality below; a rule is changed by a developer, in the package, with the hand
   labels and the probe, and `RULES_VERSION` raised: the next run is a full one, which applies it.

Nothing learns by itself beyond 1 and 2: the rules stay readable and tested.

### Quality measures

Per rule and level, over the last 90 days and since the start: decided, applied unchanged, corrected, dismissed (and
why), reverted, linked by contributors; the precision = applied / decided, with its lower bound (no error among `n`
decisions means less than 3/`n` errors, 95 % confidence: 300 decisions without error, less than 1 %). An endpoint
(`GET /documents/link-suggestions/stats`) and a panel of the tab show them.

## Step 2: the moderators' interface

Design only, nothing implemented yet. Step 1 gives the data and the read routes (list, one document, dismiss, names,
stats, see [Status](#status)); step 2 adds the UI and the writes: apply, correct, save an inline edit.

### Where

A tab **"Missing links"** of `/moderation` (`src/views/moderation`, `/moderation/missing-links`), for the topoguide
moderators like "Broken links" and "Duplicate images". Not a fourth view of the "Broken links" tab: the volume
(166 000), the filters and the quality panel make it a work of its own, and its routes already share the tag "Link
and image checks" of the API.

No count in the pill of the moderation menu (`moderation-count` store): 166 000 is no call to action. The tab shows
the total of the current filters (`total`, and `counts` by level).

### Design, in steps

Each step is usable alone; the next one starts when the moderators have used the previous one.

| Step | What | UI | API |
| --- | --- | --- | --- |
| 2.0 | **Mock-ups** | An artifact page with real suggestions of the production copy (as the validation page): the list, a box, the correct and inline edit dialogs; tried by two or three moderators | none |
| 2.1 | **Read and dismiss** | The tab, the list and its filters, Dismiss with its reason | `area` filter, the areas of the targets |
| 2.2 | **Apply, correct, move** | The buttons of a line, Apply all of a box | `POST .../apply` |
| 2.3 | **Inline edit** | A field in a text area, the suggestions highlighted | `POST .../save` |
| 2.4 | **Quality panel** | Measures per rule, names set aside, runs | none (`/stats`, `/name`) |

The measures start with 2.1: the dismissals already tell which rules and names go wrong, before anything is written.

### The list

`GET /documents/link-suggestions` already returns one entry per locale (document and language), the most
suggestions first, with an excerpt per suggestion.

- **Filters**: level (`high` by default), rule, action (all by default), document type, language, and **area** (new: the
  documents associated with an area, through `area_associations`, to work on one's region). Kept in the query of the
  page, as the other tabs.
- **A box per locale**: the document (icon, title, link to it), the language, its version; one line per suggestion,
  its excerpt with a **more context** link (the whole paragraph);
  at the bottom **Apply all** (the `high` lines only), **Edit inline** (2.3), **Open the editor**.
- **A line** by action:

| Action | Shows | Buttons |
| --- | --- | --- |
| `add` | The excerpt, the name highlighted; the target (icon, title, link, its area); why: `associated`, `3.2 km`, `short name`, `generic: parking`; the other mentions, if any | Apply, Correct, Dismiss |
| `remove` | The excerpt with the second link; the target linked twice, where the link kept is | Remove, Dismiss |
| `retarget` | The link, the document linked now and the one its words name | Retarget, Dismiss |

- **Dismiss** opens a menu of the reasons (`wrong_target`, `not_a_name`, `not_useful`) or none; the line goes away.
  A pair dismissed is not suggested again; a name dismissed often goes down, then is set aside (the feedback loop of
  step 1).
- **A stale line** (`stale`: the text changed since the analysis, the next run updates it within 10 minutes) is
  greyed out, its buttons disabled.
- Paging: **More** at the bottom (`offset`, `limit`), as "Broken links". A box disappears when its last line is
  done.

### Apply, correct, move: the endpoint

`POST /documents/link-suggestions/apply`, moderators only:

```json
{
  "document_id": 123, "lang": "fr", "version": 45,
  "items": [
    {"id": 1},
    {"id": 2, "target_id": 678},
    {"id": 3, "field": "description", "start": 210, "end": 232}
  ]
}
```

- **An `id` alone**: as suggested; outcome `applied`. `add` writes `[[waypoints/ID|words]]` around the words,
  `remove` keeps the words of the second link without the link, `retarget` changes the document of the link.
- **With `target_id`** (another document) **or `field`, `start`, `end`** (other words: more, fewer, or another
  mention of the name): outcome `corrected`; the decision keeps both, what was suggested and what was written: the
  measures need it.
- **Checks**, any failing refuses the whole call: the locale is at `version` (else 409: the UI reloads the box), each
  suggestion belongs to that locale, the words at its positions are still the ones suggested, no position inside an
  existing link, a target that exists and is not merged (the one given, else the one suggested: merged since the run
  or the undo wrote the suggestion, 400 to reload), a collaborative document.
- **Writes**, in one transaction: the fields, **one version of that locale** (`update_version(..., [lang])`) by the
  moderator, with the comment in its language; the decisions (with the version id: the job finds a revert from it);
  the suggestions done are deleted. As the site addresses rewrite (`views/site_addresses.py`): cache version, search
  index; the feed is not touched (texts only).
- **The rest of the box stays usable**: the endpoint knows what it inserted, so it shifts the positions of the other
  suggestions of the locale and sets their version to the new one; it returns them, with the new version and the
  versions to compare (a link "See the change" to the diff page of the UI, `/{type}/diff/{id}/{lang}/{from}/{to}`).
- **Apply all** of a box is the same call with all its `high` lines: one version for all of them. A document with
  suggestions in two languages gets two versions, one per language, each commented in its language.

### Drafts and undo

In the UI, Apply, Correct and Dismiss only mark the lines: a box saves them in one go (**Save**: one apply of all its
links, then a dismissal per line dismissed), and a mark is cancelled before that without a trace. A line saved has
**Undo**, `POST /documents/link-suggestions/undo` `{"decision": 12, "version": 46}`, for the moderator's own
decisions (the ids are in the answers of apply and dismiss):

- **A dismissal**: the decision is deleted, no version; the suggestion is back, at its place if the text (the same
  locale) did not change since, else (its other mentions left to the next run): an `add` at the same words in plain text
  (not in a link, a URL, code or a quote), the nearest; a `retarget` on the nearest link to the document linked then with the
  same label (not in code); a `remove`, nothing (its places are for the next run). Words gone from the text, the pair
  suggested meanwhile, an `add` whose target is linked meanwhile, a target merged since (applied as suggested, it would
  link the retired id), or an `add` whose name a moderator (or the feedback) set aside since: the answer has `restored:
  null`, nothing back until a run analyses the text again (its next edit, a change of the level of its names, or the
  full run: the undo itself does not queue it). A name lowered to check since puts the suggestion back at `check`. A run
  that read the decisions before the undo reads them again under the lock before it writes, so it does not drop the
  suggestion back; and it leaves the suggestions of a text written since it read it (an edit, an apply, an undo),
  analysed again by the next run. Such a run may still write the same suggestion again under a new id: an apply of the
  id the undo returned then answers 400 (not a suggestion of this text), to reload. A target merged since is checked for
  an `add` or a `retarget`, and for a `remove` too (a duplicate of any type: an article, an image...): gone or a
  redirect, nothing back.
- **A link applied**: refused (409) unless the locale is at `version`, the version the moderator saw, and has not been
  edited since the apply but by other applies or undos (`restore.after`, the version the apply wrote, and
  `restore.locale`, its locale: a locale deleted and written again starts at version 1; carried along by an apply or an
  undo unless it touched a link to that document with those words, e.g. a duplicate removed): edited by someone else
  since, the link found could be theirs, at the same words; it is reverted from the history, as any other (the job sees
  the pair unlinked again and records the revert). Else a new version without the link (an `add`: its words; a
  `retarget`: the link replaced, as it was, with its language and section), commented `Liens internes annulés : 1`; the
  other suggestions follow the new text (after a `retarget` undone, an `add` of the document linked again is deleted, as
  after an apply), the decision is deleted (no revert: the measures count nothing) and the suggestion is back at its
  words, as for a dismissal (`restored: null` when the words of the suggestion are not in plain text any more, e.g.
  after a correction to other words). The link undone is the only one to that document with those words in the field of
  the decision, a link in code not counted: several, or none, is a 409.
- **Either** is refused (409) on a document merged or made personal since: its row is locked first, so a merge waits
  for the undo, or is seen by it.
- A duplicate removed is not undone (its links are back from the history); nor the decisions recorded before
  `link_suggestion_decisions.restore`, which keeps what a decision needs to be undone: the suggestion as it was, and
  the link written.

**The comment**, in the language of the locale (`c2corg_api/linksuggest/comments.py`, the 9 languages of the site),
with the counts: `Liens internes ajoutés : 3`, `Internal links added: 3`, `Lien interne en double retiré`... A fixed
text, recognizable in the recent changes (see [Open questions](#open-questions)).

### Correct

The dialog of **Correct** on an `add` line:

- **Another document**: the search field of the site (the documents search of the association dialogs), filled with
  the words, the waypoints and routes first; the targets of the same name near the document would need the index, so
  the search is enough.
- **Other words**: the excerpt with its words clickable, to widen or narrow the selection
  (`l'[[...|Aiguille du Midi]]` instead of `Midi`), on word boundaries.
- **Another mention**: the other mentions of the name (`mentions`), with their excerpts; one link per document, so
  moving it is choosing another one. Also on the line itself: under "Also mentioned", each mention has **Link here
  instead** (outcome `corrected`), without opening the dialog.

### Inline edit

For what a click cannot do: a link the job missed, a typo next to the name, two links on the same line.

- `GET /documents/link-suggestions/{id}` returns the fields of each locale with their text and the version; the UI
  shows one field in a text area, the suggestions highlighted, a button on each one writes its link into the text
  area (at its position, shifted as the text changes); the moderator also types freely.
- **Save**: `POST /documents/link-suggestions/save` with `document_id`, `lang`, `version`, the changed fields, and
  the ids applied in the text area. Same checks of the version, same comment, one version; the API reads the saved
  text again: a suggestion whose target is now linked is `applied` (or `corrected` elsewhere than suggested), the
  others are left to the next run.
- Not the document `PUT` of the editor: it takes the whole document, every locale, and records no decision. **Open
  the editor** stays for the large changes (step 3 adds the suggestions there).

### Quality panel

A view of the tab, from `GET /documents/link-suggestions/stats` (90 days; since the start later):

- **Per rule and level**: open, applied, corrected, dismissed by reason, reverted, linked by contributors, the
  precision and its lower bound (95 %), the moderators who decided; **ready for automatic links** when the rule
  meets the threshold, and its switch ([Automatic links](#automatic-links-later-on-the-measures)).
- **The names**: those set aside or lowered by the feedback, with their counts, and the moderators' overrides;
  buttons Allow, Check, Set aside, Back to the decisions (`POST /documents/link-suggestions/name`).
- **The runs**: the last ones, their time, duration, counts; a failed run in red with its error.

### Automatic links: later, on the measures

No link is written without a moderator at first. The switch comes once the moderators' decisions show a rule is
without risk, and it can be undone at once.

**When a rule can be switched on.** A rule (and level) qualifies when its measures show, over 90 days: **300
decisions or more, by 3 moderators or more, no correction, no dismissal and no revert** (less than 1 % of errors,
95 % confidence; `automatic_ready` of the stats). Only the decisions made on the **current version of the rules**
count: the package's `RULES_VERSION` (recorded on each run already) is to be written on each suggestion and each
decision too, so a rule changed since keeps no old decisions in its measures. `assoc_full`, capitalized (56 000
suggestions, 50/50 on the validation page) is the likely first one.

**Who switches.** A toggle per rule in the [quality panel](#quality-panel), not a setting that needs a deployment:

- switching on is offered only when the rule meets the threshold on the current `rules_version`, and the decision is
  announced and agreed on the [forum](https://forum.camptocamp.org/t/wikilinks-internes/371748) first;
- any moderator can switch it off, at any time;
- a setting of the server (`link_suggestions.automatic`, off by default) stays as the switch for all of them.

**What it writes.**

- A **bot account** (e.g. "Liens internes") is the author: the history and the recent changes show it, and it can be
  filtered out of them.
- The same code as the apply endpoint (its checks, one version per locale, the comment in the language of the
  locale), the decisions recorded with outcome `automatic`.
- `add` suggestions of level `high` only: no removal and no retarget.
- It leaves out a text changed since its analysis, a document edited in the last 24 hours (someone may be editing
  it), and the protected documents.
- A limit per day.

**Starting.**

- Before: a forum and news post to tell the contributors ([Open questions](#open-questions)).
- First week: about 50 links a day, listed in an **Automatic links** view of the tab, where the moderators check a
  sample, as on the validation page.
- Then a few hundred a day: the 56 000 links of `assoc_full` take about 6 months at 300 a day, 2 months at 1 000. The
  pace is what the recent changes can take.

**Stopping at the first doubt.** The job already finds the reverts:

- an automatic rule whose links are reverted over a threshold (e.g. 3 of its last 200) is switched off by the job
  itself, and the tab says why;
- a moderator dismissing a suggestion of an automatic rule in the list counts the same.

### The mock-up

A clickable mock-up (a private claude.ai page, shared with the moderators who try it): 57 texts with 211 suggestions
drawn from the production run, in every action, rule, document type and several languages, with the areas of the
site. Apply, Apply all, Correct, Dismiss and the inline edit work on a copy of the texts, and show the versions they
would write with their comments; each moderator's clicks are saved, and a quality panel counts them per rule.
Its data comes from the production copy (`guidebook.link_suggestions`, the texts) and the areas from the API.

Decided: **one box per document locale** (as the list returns them); the comment gives **the counts only**.

The moderators' feedback is gathered on the forum. To discuss there:

- Apply all: the `high` lines only, all with the `check` ones unticked first, or none?
- Is the area filter enough to share the work, or should a moderator "take" an area?
- Are the excerpts long enough to decide ("more context" shows the whole paragraph)?
- Duplicates and retargets in the same list, apart, or later?

## Step 3: help in the editor

Built, in review: the endpoint ([#3011](https://github.com/c2corg/v6_api/pull/3011)), the link dialog
([c2c_ui#5711](https://github.com/c2corg/c2c_ui/pull/5711)), the Missing links panel
([c2c_ui#5712](https://github.com/c2corg/c2c_ui/pull/5712)), the underlines and the card
([c2c_ui#5713](https://github.com/c2corg/c2c_ui/pull/5713)). Designed on
[the mock-ups](https://claude.ai/artifact/DcF3XKPsSKFPUkNy6Pef6C) (real production texts, light and dark themes,
desktop and phone). The suggestions of the text being edited, for every contributor,
and a link dialog that writes wikilinks. Not the moderators' list: the suggestions are offered to everyone, so they
are not handled like the moderators' ones.

The principle: **what is offered is pertinent enough to be linked as it is.** So:

- **Links to add only**: no duplicate to remove, no link to retarget (they stay in the moderators' list).
- **No rule, no level, no reason shown**: the contributor sees the words and the document (its type, elevation and
  range). The `check` suggestions are shown like the `high` ones, without a mark.
- **Left out**: the names the moderators set aside, and the pairs (document, language, target) they dismissed.
- **Two actions**: **Link** (as suggested), and **Change…**: another document, other words, or another place (another
  mention of the name, one link per document). No dismissal, no **Link all**: each link is written by the
  contributor, one at a time.
- **Nothing recorded**: the editor calls no moderation route (no apply, no dismiss, no decision); a link written is an
  ordinary version of the document. The job counts it as `linked_by_contributor`, as for any edit.

### In the editor

- **Underlines in the text**, for everyone by default: the textarea stays a plain textarea (undo, IME, spell check,
  screen readers, the toolbar and the paste rule unchanged). A copy of its text is drawn behind it, with the same font,
  padding, wrapping and scrollbar gutter and a transparent text, the words of the suggestions underlined (dotted). A
  click or a tap on underlined words opens a small card: the document, **Link**, **Change…**. Rejected: CodeMirror or
  a `contenteditable` (a new editor, phone IME bugs, 150 kB), the CSS Custom Highlight API (does not reach a
  textarea).
- **A Missing links button** in the toolbar, with the count of the field, opens a panel (where the images and emojis
  panels open): a row per suggestion, its excerpt, the document, **Link**, **Change…**, **Show** (selects the words in
  the text). The keyboard and screen reader path, and the main one on phones. A switch turns the underlines off: a
  preference of the user, kept on all their devices as the other UI preferences (`/users/ui-preferences`, the
  welcome tour seen...).
- **Change…** opens the link dialog (below) on the suggestion: the document (the suggested one marked, the others of
  the name, the documents associated, a search), the words (a tap widens or narrows them, as the moderators' Correct
  dialog) and the place (the other mentions of the name, when there are some).
- **Never in the way**: the API is called when the editor opens, then 2 s after the last keystroke (one call for all
  the fields of the language, at most one in flight, a keystroke cancels it, at most one per 5 s; not while the tab is
  hidden nor in preview). The underlines move with the text being typed (an edit inside one removes it until the next
  answer). The card opens on a click, a tap or **Alt+Enter** only, and a keystroke closes it; the panel never opens by
  itself. A link is written with the native undo. An error is silent (a grey badge, Retry in the panel).
- **Accessibility**: the overlay is `aria-hidden`; the button is named with the count; **Alt+Enter** with the caret in
  underlined words opens the card, focus on **Link**, **Esc** back to the caret; a polite live region after a link
  ("Linked to Barre des Écrins, 3 left"), nothing while typing.
- **On a phone**: a tap keeps the native caret and keyboard, and a bar pinned above the keyboard (VisualViewport)
  replaces the card; the panel and the dialog take the whole width.
- Not shown for the documents the job does not analyse (outings, accident reports, personal articles, profiles).

### The link dialog

The link button of the editor opens a dialog with two tabs:

- **Camptocamp document** (by default): a search filled with the selected words, the documents associated with the
  edited one first (from the editor, without a call), then the search of the site (`GET /search`, in the language
  edited), with type filters. The label is the selected words, or the title of the document. It writes
  `[[type/id|label]]` and shows it before.
- **Web address**: a camptocamp.org address of a document (as the paste rule, `parseSiteDocumentAddress`) is written
  `[[type/id#anchor|label]]`, its title read from `GET /documents/link/{id}`; other addresses `[text](url)`.

It needs no new API route: it can come first.

### The endpoint

`POST /documents/link-suggestions/match`, logged-in users, by the same package as the job (`analyse_locale`, the
generic words included): one implementation, the same rules. The UI calls it as above, never at each keystroke. The
inline edit of the moderators (step 2) can use it too.

```json
{
  "document_id": 53811, "document_type": "r", "lang": "fr",
  "fields": {"summary": "...", "description": "...", "remarks": "..."},
  "associations": [37978, 38093, 104115, 104143, 106737, 53820],
  "point": [711852.2, 5604640.9]
}
```

- `document_id` null for a document being created; `associations` and `point` (EPSG:3857) are the editor's, saved or
  not: a waypoint just associated already counts.
- Returns `{"analysed": true, "suggestions": [...]}` (`analysed` false for a type the job skips); each suggestion:
  `field`, `start`, `end` (code points, as the moderators' routes), `matched`, `mentions` (the other places of the
  name), and `target` (`document_id`, `document_type`, `waypoint_type`, `title`, `title_prefix`, `elevation`, the
  range): what the card shows, without another call. No `action`, `rule`, `level` nor reason.
- Writes nothing. Limits: 200 000 characters of text and 500 associations (400); a rate limit of its own, 200 calls
  in 15 minutes per account by default (`rate_limiting.link_suggestions_match_limit`, a 429 the UI treats as
  silence), not the write quota of the account, which a call after each pause in typing would use up.
- Built (`feature/link-suggestions-match`): `load.call_index` builds the index of the call, `runs.read_feedback`
  reads the decisions of the locale only and `runs.name_levels` the levels of the names suggested; on the demo
  database, 60 to 110 ms a call.

### Steps

1. **The link dialog** (UI only), built: c2c_ui#5711.
2. **The endpoint, then the panel**: the button, the count, the list, **Change…**, built: #3011, c2c_ui#5712.
3. **The underlines and the card**, the bar of the phones, built: c2c_ui#5713.
4. **Autocomplete on `[[`**, a later step: a list of documents at the cursor when `[[` is typed, placed by the overlay.

### Cost of a call

The API runs 12 workers on each of 3 hosts: an index in the memory of each worker (1.5 GB with the prototype, 110 MB
compact) would be multiplied by 36. So **a call keeps nothing in memory**: it reads from the database the
waypoints and routes within 30 km of the document (or of its associated routes and waypoints) and those associated
with it, builds their index, and matches. Measured on the production copy (`bench_call.py`, a prototype script
removed since; 100 documents drawn):

| | Median | p90 | Max |
| --- | ---: | ---: | ---: |
| Targets read | 1 270 | | 7 000 |
| Reading them (one spatial query) | 99 ms | 463 ms | 2.0 s |
| Their index | 50 ms | 100 ms | |
| Matching one locale | 1 ms | 3 ms | 10 ms |
| **The call** | **150 ms** | **580 ms** | **2.0 s** |

- The capitalization rates of the names of the index are read from `link_suggestion_cap_rates` (one query by key
  list), the pairs dismissed for the document and the names set aside by one query each; the generic words add a
  query of the associated waypoints (milliseconds).
- The slowest calls are documents with many associated routes and waypoints spread out (articles, books, large
  areas): many points to search around. To keep them short: merge the points closer than a few km, cap their number,
  and reuse the targets read for the same document for a few minutes (the next calls of an editing session).
- Volume: about 190 versions a day of the documents analysed; with a few calls per editing session, about 1 000 calls
  a day, a few minutes of database and CPU a day in all, each call taking a sync worker for 0.15 s (0.6 s at p90).

A port of the generic words to the UI was considered (all their data is in the editor), but the call is cheap and two
implementations would drift apart: not kept.

## Goals

1. **Automate what is without risk**, once proven by the moderators' edits: the rules whose measures allow it
   (maybe 50 000 links).
2. **Help every contributor fix the links** when they edit a document (step 3).

The tab of the moderators serves both: their decisions are the measures.

## Decisions

- **Apply from the list: yes.** A new version by the moderator, without going through the editor; the excerpt
  shows the context, a wrong one is reverted from the history.
- **Automatic links: not at first.** The moderators decide every suggestion; the quality is measured per rule, and
  a rule becomes automatic only when its measures allow it ([Automatic links](#automatic-links-later-on-the-measures)).
  The likely first one: a document **directly** associated, its **full name**, written **capitalized**: 56 000
  suggestions (routes 52 300, waypoints 3 200, books 600, articles 200), 50/50 correct on the validation page.
- **In the editor, for every contributor: yes**, last ([Step 3](#step-3-help-in-the-editor)): everything by an
  endpoint of the API, generic words included; about 150 ms a call. Links to add only, without rule nor reason,
  Link or Change… (another document, other words, another place), the moderators' dismissals left out, nothing
  recorded.
- **One link per document, routes included**, on the first mention outside the headings and the summary when there
  is one ([Which mention](#which-mention-gets-the-link)); the other mentions shown to the moderator, who can move it.
- **The validation of the automatic group:** a private page where the moderators judge the 50 examples (correct,
  wrong, not sure, with a comment); each one's verdicts are saved for all to see, and only they can change them.
  Result: 50/50 correct (one reviewer).
- **Not in the personal articles**, as in the outings and the accident reports.
- **The comment of each version** says what the link processing did, in the language of the locale edited.
- **The tab: for the moderators only**, for now.
- **Discussion:** [forum](https://forum.camptocamp.org/t/wikilinks-internes/371748).

## Open questions

- **Recent changes.** An apply does not touch the activity feed (only the geometry, the figures and the participants
  of an outing do), but each one is a version in the recent changes and the history: do those who watch the recent
  changes want a filter on them (the comment is recognizable)?
- **Who else, later.** The tab is for the moderators; the "contributeurs réguliers" could help with the 158 000.
- **Organizing the work.** Region by region with the area filter; no count in the pill of the menu (166 000 means
  nothing). Whether a moderator should "take" an area: see [the mock-up](#the-mock-up).
- **Telling the contributors**, before the links appear in their documents (forum, news).
- **Production.** The memory of the scheduler process (about 50 MB for the names, 311 MB at the peak of a full run,
  see the measures) and the full run
  (about 15 minutes of CPU, monthly and after a change of the rules): to confirm with those who run the servers before
  the job is switched on. `association_log` is empty in the dump: to check it is filled in production (the code
  writes it).
