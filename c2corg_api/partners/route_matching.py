"""Match a partner route to the c2c route it is, by its title. Pure: no database.

A partner route (a skitour.fr topo, a gulliver.it itinerary...) is the same as a
c2c route when both lead to the same summits, go by the same name and share an
activity. The caller (`views/partner_routes.py`) finds the c2c routes of the
summits of the partner route; this module only chooses among them. The rules are
cheap and explainable, and err on the side of no match: a wrong route next to
the conditions of a ski tour is worse than none.

- **Words.** A title is folded to a set of words with `places.full_key` (lower
  case, no accent, no punctuation, no bracketed text, no elevation, the German
  suffixes joined): "Roc Rouge, De St François Longchamp" and "Roc Rouge De St
  Francois Longchamp" are the same set.
- **The summit is not the route.** The partner titles often start with the summit
  ("Roc Rouge, De St François Longchamp") and so do the c2c routes, in a prefix
  of their own (`title_prefix`: "Roc Rouge" + "De St François Longchamp"). The
  words of the summit are left out of both sides before they are compared: the
  names of the summits of the partner route (the titles of the c2c waypoints its
  outings go through, in every language) and the prefix of the c2c route. Left in,
  they would make two routes of the same summit alike whatever their names ("Pic
  Test, Z" and "Pic Test Autre" share 2 words of 4). A title with no word left
  says nothing of the route (a topo called by its summit only) and matches no
  route.
- **Score.** The Jaccard index of the two sets of words (the words in common over
  the words of both), from 0 to 1, of the best locale of the c2c route (the
  title of each language is tried).
- **Activity.** Only the c2c routes that share an activity with the partner route
  compete (a hiking route is not the same as a ski tour, whatever its name).
- **Match.** The best c2c route when its score is at least `MIN_SIMILARITY` and
  no other competing route scores within `AMBIGUITY` of it (a gap of exactly
  `AMBIGUITY` is not within): two routes of the same name, or two names as like
  the title, give no match. The other route counts even when its own score is
  below `MIN_SIMILARITY`.

The scores are exact fractions, so that the thresholds do not depend on the
rounding of floats; the score returned is a float.

This is the matcher of the first design of the partner routes (a job that stored
the matches), ported to a read-time one. The thresholds and the tie rule are the
same; what changed is the summit: it was kept in the comparison (the best of the
title with and without the prefix), it is now taken out of both sides.
"""

from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from functools import lru_cache

from c2corg_api.partners import places

# the least score of a match, and the margin over the second best one it needs
MIN_SIMILARITY = Fraction(1, 2)
AMBIGUITY = Fraction(1, 10)

# how a match was found: the name of the routes (the only method yet)
METHOD = 'name'


@lru_cache(maxsize=8192)
def words(title: str | None) -> frozenset[str]:
    """Return the folded words of a title: `frozenset()` when it has none."""
    return frozenset(places.full_key(title).split())


def _jaccard(a: frozenset[str], b: frozenset[str]) -> Fraction:
    if not a or not b:
        return Fraction(0)
    common = len(a & b)
    return Fraction(common, len(a | b)) if common else Fraction(0)


def similarity(a: str | None, b: str | None) -> float:
    """Return the Jaccard index of the folded words of two titles."""
    return float(_jaccard(words(a), words(b)))


def scores(
    title: str | None,
    activities: Iterable[str],
    candidates: Iterable[Mapping],
    summits: Iterable[str | None] = (),
) -> list[tuple[int, Fraction]]:
    """Return `[(document_id, score)]` of the competing routes, the best first.

    `candidates` are the locales of the c2c routes (one row per locale, a route
    can have several): mappings with `document_id`, `activities`, `title` and
    `title_prefix`. `summits` are the names of the summits of the partner route.
    Only the routes sharing an activity with `activities` compete; the score of a
    route is that of its best locale. Ties are in the order of the document id.
    """
    wanted = set(activities or ())
    if not wanted or not words(title):
        return []
    summit_words = frozenset().union(*(words(name) for name in summits))
    best: dict[int, Fraction] = {}
    for row in candidates:
        if not wanted & set(row.get('activities') or ()):
            continue
        ignored = summit_words | words(row.get('title_prefix'))
        score = _jaccard(words(title) - ignored, words(row.get('title')) - ignored)
        document_id = row['document_id']
        best[document_id] = max(best.get(document_id, Fraction(0)), score)
    return sorted(best.items(), key=lambda item: (-item[1], item[0]))


def pick_route(
    title: str | None,
    activities: Iterable[str],
    candidates: Sequence[Mapping],
    summits: Iterable[str | None] = (),
) -> tuple[int, float] | None:
    """Return `(document_id, score)` of the c2c route a partner route is, or None.

    The best of the `candidates` (see `scores`) when it is like enough and no
    other route is close to it.
    """
    ranked = scores(title, activities, candidates, summits)
    if not ranked or ranked[0][1] < MIN_SIMILARITY:
        return None
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < AMBIGUITY:
        return None
    return ranked[0][0], float(ranked[0][1])
