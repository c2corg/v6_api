"""Match a partner route to the c2c route it is, by its title. Pure: no database.

The caller (`views/partner_routes.py`) finds the c2c routes of the summits of the
partner route; this module chooses among them. The rules are cheap and err on the
side of no match: a wrong route next to the conditions of a ski tour is worse than
none (see docs/partner-outings.md, "The match").

- Titles are folded to sets of words (`places.full_key`: no case, accent,
  punctuation, bracketed text or elevation).
- The words of the summit are left out of both sides: the names of the summits of
  the partner route, and the `title_prefix` of the c2c route. Left in, two routes
  of one summit would look alike whatever their names. A title with no word left
  matches nothing.
- Only the c2c routes that share an activity with the partner route compete. The
  score is the Jaccard index of the two sets, as an exact fraction (the thresholds
  do not depend on float rounding), of the best locale of the c2c route.
- The best route is the match when its score is at least `MIN_SIMILARITY` and no
  other competing route (even one under it) is within `AMBIGUITY` of it: a gap of
  exactly `AMBIGUITY` is not within.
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
