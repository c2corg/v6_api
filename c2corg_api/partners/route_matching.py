"""Match a partner route to the c2c route it is, by its title. Pure: no database.

The caller (`views/partner_routes.py`) finds the c2c routes of the summits of the
partner route; this module chooses among them. The rules are cheap and err on the
side of no match: a wrong route next to the conditions of a ski tour is worse than
none (see docs/partner-outings.md, "The match").

- Titles are folded to sets of words (`places.full_key`: no case, accent,
  punctuation or elevation; the Gulliver order put right), minus the stop words
  ("da", "par", "de la", "via"...). The compass is one word whatever the language
  and the spelling: "Nord-Ouest", "nord ovest", "NW" and "Nordwest" are `NW`;
  "voie normale", "via normale" and "Normalweg" are one word too, and so is each
  kind of route: "arête", "cresta" and "Grat"; "couloir" and "canale"; "face",
  "parete" and "Wand"; "versant", "versante" and "Flanke"...
- The words of the summit are left out of both sides: the names of the summits of
  the partner route, the summit its title names ("Rocher Blanc, par la Combe
  Madame"; "Giradili (Punta) – ..."), and the `title_prefix` of the c2c route.
  Left in, two routes of one summit would look alike whatever their names. A title
  with no word left matches nothing.
- A c2c locale whose `title_prefix` names another summit than the title does (no
  distinctive word in common: not "Col", "Pointe", "Grand"...) neither matches nor
  blocks: it is not a candidate.
- Only the c2c routes that share an activity with the partner route compete. The
  score is the Jaccard index of the two sets, as an exact fraction (the thresholds
  do not depend on float rounding), of the best locale of the c2c route.
- The best route is the match when its score is at least `MIN_SIMILARITY` and no
  other competing route (even one under it) is within `AMBIGUITY` of it: a gap of
  exactly `AMBIGUITY` is not within.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from functools import lru_cache

from c2corg_api.partners import places

# the least score of a match, and the margin over the second best one it needs
MIN_SIMILARITY = Fraction(1, 2)
AMBIGUITY = Fraction(1, 10)

# how a match was found: the name of the routes (the only method yet)
METHOD = 'name'


# stop words: articles, prepositions and conjunctions of the languages of the titles
_STOP = frozenset(
    (
        'a al alla alle ai agli allo au aux avec by con d da dai dal dall dalla'
        ' dalle dallo dans de degli dei del dell della delle dello depuis des di du'
        ' ed en et for from il im in l la le les lo mit of on ou per par sul sulla'
        ' sur the to und uber vers via vom von zu zum zur e o'
    ).split()
)
# `e` and `o` ("and", "or") are a compass only right after one of these
_ROUTE_WORDS = frozenset(
    (
        'versant versante face couloir canale arete cresta crete pilier flanc'
        ' flanke parete spigolo sperone combe pente grat wand'
    ).split()
)
_COMPASS = {
    **dict.fromkeys(('nord', 'north', 'n'), 'N'),
    **dict.fromkeys(('sud', 'south', 's'), 'S'),
    **dict.fromkeys(('est', 'east', 'ost'), 'E'),
    # `ouest` is `oust` once folded (ue -> u)
    **dict.fromkeys(('oust', 'ovest', 'west', 'w'), 'W'),
    **{
        name: name.upper()
        for name in 'ne nw se sw nne nnw ene ese sse ssw wsw wnw'.split()
    },
    'nno': 'NNW',
}
_MERGED = {
    a + b: x + y
    for a, x in (('nord', 'N'), ('north', 'N'), ('sud', 'S'), ('south', 'S'))
    for b, y in (('est', 'E'), ('east', 'E'), ('ost', 'E'), ('oust', 'W'))
    + (('ovest', 'W'), ('west', 'W'))
}
# a compass joined to a route word: "Nordflanke", "Nordwand"
_JOINED = re.compile(
    '^({})({})$'.format(
        '|'.join(
            sorted(
                {'nord', 'sud', 'ost', 'west', 'est', 'north', 'south', 'east'}
                | set(_MERGED),
                key=len,
                reverse=True,
            )
        ),
        'flanke|wand|grat|kante|hang|seite|couloir|canale|cresta',
    )
)
# the normal route, as the sites say it
_NORMAL = 'NORMAL'
_NORMAL_PAIRS = {
    ('voie', 'normale'),
    ('via', 'normale'),
    ('normale', 'route'),
    ('normal', 'route'),
    ('klassischer', 'weg'),
    ('normale', 'voie'),
}
_NORMAL_WORDS = {'normalweg', 'vn', 'normale', 'normal'}
# the kinds of route, one word whatever the language
_KINDS = {
    word: kind
    for kind, names in {
        'RIDGE': 'arete cresta crete grat ridge',
        'COULOIR': 'couloir couloirs canale canali canalone rinne gully',
        'FACE': 'face parete wand',
        'SLOPE': 'versant versante flanc flanke flank',
        'TRAVERSE': 'traversee traversata travesia traverse uberschreitung',
        'LOOP': 'boucle anello rundtour',
        'PILLAR': 'pilier pilastro pfeiler',
        'SPUR': 'eperon sperone sporn',
        'GLACIER': 'glacier ghiacciaio gletscher',
    }.items()
    for word in names.split()
}
# the words of a summit name that tell no summit from another
_ANY_SUMMIT = frozenset(
    re.sub('([aou])e', r'\1', w)
    for w in (
        places._GENERIC
        + ' col colle colletto passo rocher roche rocca cresta crete tour torre'
        ' montagne dome'
    ).split()
)
# the words that are no name: the compass, the normal route, the kinds of route
_DIRECTIONS = frozenset(
    (_NORMAL, *_COMPASS.values(), *_MERGED.values(), *_KINDS.values())
)
_SEPARATOR = re.compile(r'(?:, |: | – | da | dal | dalla | dalle | dai )')
_HUT = re.compile(
    r'\b(?:refuge|rifugio|bivacco|bivouac|cabane|capanna|h[uü]tte)\b', re.I
)


# a bare `e`/`o` is a direction only after a route word ("and"/"or" in Italian)
_BARE = {'e': 'E', 'o': 'W'}
_BREAK = '|'  # between two phrases of a title
_BRACKET = re.compile(r'\(([^)0-9]*[^)]*)\)')


def _unbracket(title: str | None) -> str:
    """Return a title with the text in brackets in the line, but for elevations."""
    return _BRACKET.sub(
        lambda m: ' ' if re.fullmatch(r'[\d\s.m]*', m.group(1)) else f' {m.group(1)} ',
        places.unreverse(title),
    )


def _tokens(title: str | None, bracketed: bool = False) -> list[str]:
    text = places.unreverse(title)
    # the brackets go before the split: a comma in them is no phrase break
    text = _unbracket(title) if bracketed else re.sub(places._BRACKETS, ' ', text)
    tokens: list[str] = []
    for phrase in re.split(r'(?:, |: | – )', text):
        tokens += [_BREAK, *places.full_key(phrase).split()]
    tokens = tokens[1:]
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if i + 1 < len(tokens) and (token, tokens[i + 1]) in _NORMAL_PAIRS:
            out.append(_NORMAL)
            i += 2
        elif token in _NORMAL_WORDS:
            out.append(_NORMAL)
            i += 1
        else:
            out.append(token)
            i += 1
    result: list[str] = []
    for index, token in enumerate(out):
        previous = out[index - 1] if index else ''
        if token in _BARE:
            if previous in _ROUTE_WORDS:
                result.append(_BARE[token])
        elif token in _MERGED:
            result.append(_MERGED[token])
        elif token in _COMPASS:
            result.append(_COMPASS[token])
        elif _JOINED.match(token):
            compass, route_word = _JOINED.match(token).groups()
            result.append(_MERGED.get(compass) or _COMPASS[compass])
            result.append(_KINDS.get(route_word, route_word))
        elif token in _KINDS:
            result.append(_KINDS[token])
        elif token not in _STOP:
            result.append(token)
    # two directions in a row are one: "nord ouest" is `NW`
    # (but not across two phrases: "Pointe Sud, Est" is `S E`)
    merged: list[str] = []
    for token in result:
        if merged and merged[-1] in ('N', 'S') and token in ('E', 'W'):
            merged[-1] += token
        else:
            merged.append(token)
    return [t for t in merged if t != _BREAK] or [t for t in tokens if t != _BREAK]


@lru_cache(maxsize=8192)
def words(title: str | None, bracketed: bool = False) -> frozenset[str]:
    """Return the folded words of a title: `frozenset()` when it has none.

    The text in brackets is left out, unless `bracketed`.
    """
    return frozenset(_tokens(title, bracketed))


def title_summit(title: str | None) -> str | None:
    """Return the summit a partner title names, or None.

    "Punta Giradili" for "Giradili (Punta) – Gullich"; else what comes before the
    first ", ", ": " or " – " ("Rocher Blanc" for "Rocher Blanc, Par la Combe
    Madame") when something follows.
    """
    named = places.reversed_summit(title)
    if named:
        return named
    head, *tail = _SEPARATOR.split(title or '', 1)
    return head.strip() if tail and tail[0].strip() and head.strip() else None


def _distinctive(name: str | None) -> frozenset[str]:
    return frozenset(
        w for w in words(name) if w not in _ANY_SUMMIT and w not in _DIRECTIONS
    )


def _same_summit(named: str | None, prefix: str | None) -> bool:
    """Tell if a c2c `title_prefix` can be the summit a title names (`named`).

    Not a hut for a summit; and more than half of the distinctive words of the
    shorter name are in the other. No distinctive word on either side: no
    constraint.
    """
    if not named or not prefix:
        return True
    if bool(_HUT.search(named)) != bool(_HUT.search(prefix)):
        return False
    a, b = _distinctive(named), _distinctive(prefix)
    return not a or not b or 2 * len(a & b) > min(len(a), len(b))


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
    route is that of its best locale (and, for each, of the best of its words with
    and without the text in brackets). Ties are in the order of the document id.
    """
    wanted = set(activities or ())
    if not wanted or not words(title):
        return []
    named = title_summit(title)
    names = ([named] if named else []) + [name for name in summits if name]
    summit_words = {
        flag: frozenset().union(*(words(name, flag) for name in names))
        for flag in (False, True)
    }
    best: dict[int, Fraction] = {}
    for row in candidates:
        if not wanted & set(row.get('activities') or ()):
            continue
        if not _same_summit(named, row.get('title_prefix')):
            continue
        score = Fraction(0)
        for flag in (False, True):  # the best with and without the brackets
            ignored = summit_words[flag] | words(row.get('title_prefix'), flag)
            score = max(
                score,
                _jaccard(
                    words(title, flag) - ignored,
                    words(row.get('title'), flag) - ignored,
                ),
            )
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
