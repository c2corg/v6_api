# Link suggestions: prototype

Finds the waypoints and routes **named** in the texts of the documents but **not linked**, to suggest
`[[waypoints/ID|name]]` links to the moderators. Standalone script, first step of the analysis: no API change.

```bash
uv run --no-project --python 3.13 --with 'psycopg[binary]' python scripts/link-suggestions/probe.py \
    --dsn postgresql://postgres:test@localhost:5432/c2corg --out /tmp/ls
```

It writes `suggestions.csv` (one row per locale and target), `recall.csv` (the links already written, turned back
into plain text: found again or not) and `cap_rates.csv`. About 2 minutes on the demo database (24 000 locales,
31 M characters).

`bench.py` (same command line, without `--out`) measures the time and memory of each phase, and of the incremental
cases: the figures of the section "Measures" of [docs/link-suggestions.md](../../docs/link-suggestions.md).
`bench_call.py` (`--cap-rates` of the probe's output) measures one call of a match endpoint that keeps no index in
memory: the section "Cost of a call" of the same page.
`mentions.py` (same arguments, `--out`) studies the links already written: the same document linked several times
(`duplicates.csv`), and which mention of a name gets the link (`mentions.csv`).

## How it works

1. **Index** the titles of the waypoints and routes (every language), folded: lower case, no accent, no text in
   brackets, no elevation at the end. Also: the name without its generic words (`Pointe de la Galise` → `galise`,
   the "short" name, from `c2corg_api/partners/places.py`), German compounds in one or two words, a route with its
   waypoint prefix. A route title alone only when it is a name (`Goulotte du Chien`), not a side (`Face W`, `Arête
   S`) nor a place (`Par le vallon de X`, `Depuis Arolla`, `Combe de Drône`).
2. **Read** the texts without what is not plain text (links, URLs, images, videos, HTML), and find the longest names
   of the index, never across a sentence.
3. **Choose the target** of a name: an associated document (or one hop away: an outing's route's waypoints...),
   else one within 10 km, else the only document of that name within 30 km.
4. **Drop**:
   - the documents already linked in the locale, and the document itself;
   - everyday words (`neige`, `chemin`, `plan`), from the corpus: a name written in lower case most of the time;
   - a name right after the noun of another kind of feature (`glacier des Diablons`, `cabane du Mont Fort`,
     `Ibon de Marboré`);
   - a name that is part of a longer one (`Plan Torette`, `Paris-Dakar`, `Col de la Maya`);
   - a short name unless the document is directly associated (`Bertol` is mostly the hut, not the Pointe).

## Results on the demo database

Precision by hand on a fresh sample (round 2: 150 suggestions, 30 per group). The last rules were added after
reading this sample, so these figures are a little optimistic:

| Group | Suggestions | Precision |
| --- | ---: | ---: |
| Associated document, full name | 12 500 | 29/30 |
| Within 10 km, full name | 8 000 | 28/29 |
| Elsewhere within 30 km, single document of that name | 2 900 | 27/28 |
| Associated document, short name | 950 | 25/29 |
| Route title alone (associated or near) | 970 | 19/23 |

Recall, on the 2 160 links already written whose label is the name of their target: 86 % found again with the right
target, 2 % with another, 12 % missed (route titles far from the document, homonyms, targets more than 30 km away).
When the label isn't the name (`ici`, `voie normale`, `arête S`), nothing can be found, as expected.

Volume: 25 000 suggestions in 8 300 documents (median 2, at most 150 a document); 20 600 of high confidence
(associated or near, full name), 17 800 of them in collaborative documents (routes, waypoints, books, areas).

## Results on the production data

On the guidebook tables of production (51 000 waypoints, 59 000 routes): 18 minutes. The suggestions are made in the
texts of all the documents but the outings and the accident reports (their authors'), 146 000 locales; how a name is
written (capitalized or not) is learnt from all the texts, outings included (496 000 locales, 375 M characters): without
them, everyday words such as `le plan` or `la roche` are taken for names.

Decided with the moderators: no suggestion in the outings nor in the accident reports; the villages and the access
points are suggested, and so are the documents already associated.

Precision by hand on 125 suggestions (25 per group, drawn when the outings were analysed too: their texts are
alike), after the last rules:

| Group | Suggestions | Precision |
| --- | ---: | ---: |
| Associated document, full name | 79 000 | 24/24 |
| Within 10 km, full name | 50 000 | 25/25 |
| Elsewhere within 30 km, single document of that name | 11 200 | 21/22 |
| Associated document, short name | 7 300 | 21/25 |
| Route title alone (associated or near) | 10 300 | 22/22 |

Recall, on the 16 100 links already written whose label is the name of their target: 80 % found again with the
right target, 1 % with another. Most of the missed ones are climbing routes named far from their crag (`No Future`,
`Congo Star`): a route title alone is only suggested near the document.

Volume: 158 000 suggestions in 55 000 documents: routes 124 000, waypoints 26 000, articles 5 500, books 2 800.

Found on the production data only: a document named so only in another language loses to one named so in the
language of the text (`Aiguille du Midi` was the cable car, whose English title it is, 833 times); a route titled
as its waypoint (`Cap Canaille - Belvédère : Canaille`) is not suggested.

## Limits

- The demo database holds only 5 000 waypoints and 5 800 routes: many names have no target, and the homonyms are
  rarer than in production.
- Precision was judged by one person (the author of the rules).
