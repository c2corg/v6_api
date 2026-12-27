"""The suggestions of one locale: the links to add, remove or retarget.

- `add`: a waypoint or route named in the text and not linked, one per target,
  on the mention chosen (see `choose`); or a generic word ("du parking") naming
  the only associated waypoint of its kind;
- `remove`: a document linked several times in plain text (not in the tables,
  pitch lines and lists, where each row is read alone): the links after the
  one kept;
- `retarget`: among the links of a waypoint or route linked several times with
  different words, one whose words are the name of another document associated
  or near: probably meant that one.

Each suggestion has a rule (the group whose quality is measured) and a level,
`high` or `check`. See docs/link-suggestions.md.
"""

import re
from dataclasses import dataclass, field

from c2corg_api.linksuggest.index import distance_km
from c2corg_api.linksuggest.matching import NEAR_KM, NOT_TARGETS, match
from c2corg_api.linksuggest.names import (
    BLANK,
    LINK_TYPE_LETTERS,
    PROFILE_TYPE,
    TARGET_TYPES,
    WIKILINK_RE,
    fold_word,
    linked_targets,
    mask,
    name_key,
)

# the version of the rules: raise it with a change of the rules, the matching
# or the names that changes the suggestions; the job then analyses every text
# again (a full run), not only those edited since
# 3: the virtual waypoints are no longer targets
# 4: nor the local products; the climbing sites get a rule of their own
# 5: the mask in linear time (a bracket in a label, an image in a legend), the ids
#    of links of 18 digits at most
# 6: a name mostly written in lower case is suggested where it is capitalized within
#    a sentence, with two significant words, for a target associated or near
# 7: no name suggested in a quote nor in a block of code
RULES_VERSION = 7

HIGH = 'high'
CHECK = 'check'
ADD = 'add'
REMOVE = 'remove'
RETARGET = 'retarget'

# what the feedback does with the suggestions of a name (see job)
BLOCK = 'block'

# the levels of the generic words: those measured right (parking 12/12,
# hut 12/12, summit 12/12, lake 11/12), the others to check (pass 9/12 then
# 15/16, shelter not measured)
GENERIC_LEVELS = {'parking': HIGH, 'hut': HIGH, 'summit': HIGH, 'lake': HIGH}

# the kinds of waypoints, their types, and their generic words by language
# (folded: no accent, lower case)
KINDS = {
    'parking': {
        'types': {'access'},
        'words': {
            'fr': 'parking',
            'it': 'parcheggio',
            'es': 'aparcamiento|parking',
            'ca': 'aparcament|parking',
            'de': 'parkplatz',
            'en': 'car park|parking|parking lot',
        },
    },
    'hut': {
        'types': {'hut'},
        'words': {
            'fr': 'refuge|cabane',
            'it': 'rifugio|capanna',
            'es': 'refugio',
            'ca': 'refugi',
            'de': 'hutte|huette',
            'en': 'hut|refuge',
        },
    },
    'summit': {
        'types': {'summit'},
        'words': {
            'fr': 'sommet',
            'it': 'vetta|cima',
            'es': 'cumbre|cima',
            'ca': 'cim',
            'de': 'gipfel',
            'en': 'summit',
        },
    },
    'pass': {
        'types': {'pass'},
        'words': {
            'fr': 'col',
            'it': 'colle|passo',
            'es': 'collado|puerto',
            'ca': 'coll|collada',
            'de': 'pass|joch',
            'en': 'col|pass',
        },
    },
    'lake': {
        'types': {'lake'},
        'words': {
            'fr': 'lac',
            'it': 'lago',
            'es': 'lago|ibon',
            'ca': 'estany',
            'de': 'see',
            'en': 'lake',
        },
    },
    'shelter': {
        'types': {'shelter', 'bivouac'},
        'words': {
            'fr': 'abri|bivouac',
            'it': 'bivacco',
            'es': 'vivac',
            'ca': 'bivac',
            'de': 'biwak',
            'en': 'bivouac|shelter',
        },
    },
}
# a definite article or a preposition with one, right before the word
ARTICLES = {
    'fr': r'le|la|l|du|au|depuis le|depuis la|depuis l',
    'it': r'il|la|l|lo|al|alla|allo|dal|dalla|dallo|del|della|dello|nel|nella',
    'es': r'el|la|al|del|desde el|desde la',
    'ca': r'el|la|l|al|del|des del|des de la',
    'de': r'der|die|das|dem|den|des|vom|zum|zur|am|beim|im',
    'en': r'the',
}
# words right after it that make it another one ("le col suivant", "du
# parking de la gare", "du refuge Elisabetta")
NOT_AFTER = (
    r'de|du|des|d|di|del|della|dello|dei|delle|dal|von|vom|of|'
    r'suivant|suivante|precedent|precedente|voisin|voisine|secondaire|inferieur|'
    r'superieur|intermediaire|principal|principale|suivants|nord|sud|est|ouest|'
    r'n|s|e|w|o|ne|nw|se|sw|no|so|successivo|precedente|superiore|inferiore|'
    r'siguiente|anterior|superior|inferior|seguent|next|previous|upper|lower|'
    r'ou|o|or|oder|et|e|y|i|and|und|ci|sotto|sopra'
)
GENERIC_PATTERNS = {
    (kind, lang): re.compile(
        rf"(?<![\w])(?:{ARTICLES[lang]})(?:\s+|')(?P<w>{words})(?![\w])"
        rf"(?!\s*['’]?\s*(?:{NOT_AFTER})\b)(?!\s*[A-Z])"
    )
    for kind, spec in KINDS.items()
    for lang, words in spec['words'].items()
}
# how far back a place of the same kind, named, takes the generic word for
# itself ("le lac de Ciomfu. Traverser l'exutoire du lac")
ANAPHORA_CHARS = 250

_LIST_RE = re.compile(r'([-*+]|\d+[.)])\s')
_LINK_RE = re.compile(r'\[\[[^\]]*\]\]')


@dataclass
class Suggestion:
    """A link to add, remove or retarget in a locale."""

    action: str
    field: str
    start: int
    end: int
    matched: str
    key: str
    target_id: int
    rule: str
    level: str
    associated: bool = False
    distance_km: float | None = None
    capitalized: bool = False
    # the link changed (retarget)
    current_target_id: int | None = None
    # add: the other mentions of the name, where the link may be moved;
    # remove: all the links to remove. [[field, start, end]]
    mentions: list = field(default_factory=list)


def context(text, pos):
    """Return the kind of line a position is in: heading, pitch, table, list or text."""
    start = text.rfind('\n', 0, pos) + 1
    end = text.find('\n', pos)
    line = text[start : end if end >= 0 else len(text)].lstrip()
    # the | of the links are not columns
    line = _LINK_RE.sub('x', line)
    if line.startswith('#'):
        return 'heading'
    if line.startswith(('L#', 'R#')):
        return 'pitch'
    if line.startswith('|') or line.count('|') >= 2:
        return 'table'
    if _LIST_RE.match(line):
        return 'list'
    return 'text'


def choose(mentions):
    """Return the mention to link.

    The first not in a heading nor in the summary, else the first.

    mentions: [(field, start, end, text, ...)] in the order of the page.
    """
    for mention in mentions:
        if mention[0] != 'summary' and context(mention[3], mention[1]) != 'heading':
            return mention
    return mentions[0]


# a climbing site is often named after the village or the place near it, which
# a text mostly means: its rule of its own, to check
CLIMBING_SITES = frozenset({'climbing_outdoor', 'climbing_indoor'})
CLIMBING_RULE = 'climbing_site'


def rule_of(mode, variant, waypoint_type=None):
    """Return the rule and the level of a mention of a name."""
    if waypoint_type in CLIMBING_SITES:
        return CLIMBING_RULE, CHECK
    level = CHECK if mode == 'far' or variant == 'short' else HIGH
    return f'{mode}_{variant}', level


def analyse_locale(
    index, cap_rates, doc_id, lang, fields, key_levels=None, doc_type=None
):
    """Return the suggestions of a locale: [Suggestion].

    fields: {field: text} in the order of the page; key_levels: {key: BLOCK or
    CHECK} from the feedback (see job).
    """
    key_levels = key_levels or {}
    doc_type = doc_type or index.types.get(doc_id)
    fields = {f: t for f, t in fields.items() if t}
    linked = set()
    for text in fields.values():
        linked |= linked_targets(text)
    neighbours = index.neighbours(doc_id)
    points = index.references(doc_id, neighbours)

    suggestions = []
    by_target = {}
    for name, text in fields.items():
        for m in match(index, doc_id, text, cap_rates, lang, neighbours, points):
            if m['target_id'] in linked:
                continue
            by_target.setdefault(m['target_id'], []).append(
                (name, m['start'], m['end'], text, m)
            )
    named = set()
    for target_id, mentions in by_target.items():
        name, start, end, _, m = choose(mentions)
        rule, level = rule_of(
            m['mode'], m['variant'], index.targets[target_id].waypoint_type
        )
        override = key_levels.get(m['key'])
        if override == BLOCK:
            continue
        if override == CHECK:
            level = CHECK
        named.add(target_id)
        suggestions.append(
            Suggestion(
                action=ADD,
                field=name,
                start=start,
                end=end,
                matched=m['matched'],
                key=m['key'],
                target_id=target_id,
                rule=rule,
                level=level,
                associated=m['associated'],
                distance_km=m['distance_km'],
                capitalized=m['capitalized'],
                mentions=[
                    [f, s, e] for f, s, e, _, _ in mentions if (f, s) != (name, start)
                ],
            )
        )
    # the generic words follow the moderators' levels of their names too
    for s in generic_words(
        index, doc_id, doc_type, lang, fields, linked | named, neighbours
    ):
        override = key_levels.get(s.key)
        if override == BLOCK:
            continue
        if override == CHECK:
            s.level = CHECK
        suggestions.append(s)
    suggestions += duplicate_links(index, fields, neighbours, points)
    return suggestions


def _fold_text(text):
    """Fold the text letter by letter (same length: the offsets stay)."""
    folded = []
    for c in text:
        f = fold_word(c)
        folded.append(f if len(f) == 1 else c)
    return ''.join(folded)


def _named_before(masked, start, kind, names):
    """Tell whether a place of this kind is named just before, not the target."""
    window = masked[max(0, start - ANAPHORA_CHARS) : start]
    words = '|'.join(w for ws in KINDS[kind]['words'].values() for w in ws.split('|'))
    for m in re.finditer(
        rf'(?i:\b(?:{words})s?\b)\s+(?:(?i:de la|de l|del|de|du|des|d|di|dal|della|'
        rf"dello|des|deth|dera)\s*['’]?\s*)?"
        rf"(?P<name>[A-Z][\w’'-]+(?:\s+[A-Z][\w’'-]+)*)"
        rf"|(?P<name2>[A-Z][\w’'-]+)\s+(?i:{words})\b",
        window,
    ):
        name = name_key(m.group('name') or m.group('name2'))
        if name and not any(name in t or t.endswith(name) for t in names):
            return True
    return False


def generic_words(index, doc_id, doc_type, lang, fields, linked, neighbours):
    """Return the suggestions of generic words.

    Generic words name the only associated waypoint of a kind.
    """
    if lang not in ARTICLES:
        return []
    associated = [
        n
        for n, hop in neighbours.items()
        if hop == 1 and n in index.targets and index.targets[n].doc_type == 'w'
    ]
    result = []
    for kind, spec in KINDS.items():
        # "jusqu'au sommet" in a route is its own summit, which its title shows
        if kind == 'summit' and doc_type == 'r':
            continue
        targets = [
            n for n in associated if index.targets[n].waypoint_type in spec['types']
        ]
        if len(targets) != 1 or targets[0] in linked:
            continue
        target = targets[0]
        names = {name_key(t) for t in index.targets[target].titles.values()}
        pattern = GENERIC_PATTERNS[(kind, lang)]
        mentions = []
        stop = False
        for name, text in fields.items():
            # the words on both sides of a blanked part do not go together: no
            # white space for the patterns
            masked = mask(text).replace(BLANK, '|')
            # the case of the original text, the letters of the folded one
            folded = _fold_text(masked)
            lowered = ''.join(
                f.lower() if o.isalpha() else f
                for f, o in zip(folded, masked, strict=True)
            )
            for m in pattern.finditer(lowered):
                if re.match(r'\s*[A-Z]', masked[m.end() :]):
                    continue
                start, end = m.start('w'), m.end('w')
                if _named_before(masked, start, kind, names):
                    stop = True
                    break
                mentions.append((name, start, end, text))
            if stop:
                break
        if not mentions:
            continue
        name, start, end, text = choose(mentions)
        result.append(
            Suggestion(
                action=ADD,
                field=name,
                start=start,
                end=end,
                matched=text[start:end],
                key=name_key(text[start:end]),
                target_id=target,
                rule=f'generic_{kind}',
                level=GENERIC_LEVELS.get(kind, CHECK),
                associated=True,
                mentions=[
                    [f, s, e] for f, s, e, _ in mentions if (f, s) != (name, start)
                ],
            )
        )
    return result


def duplicate_links(index, fields, neighbours, points):
    """Return the links to remove (a document linked twice) or retarget."""
    links = {}  # {target: [(field, start, end, label, text)]}
    types = {}  # {(field, start): type letter} of each link
    for name, text in fields.items():
        for m in WIKILINK_RE.finditer(text):
            letter = LINK_TYPE_LETTERS.get(m.group('type'))
            if letter in (None, PROFILE_TYPE):
                continue
            types[(name, m.start())] = letter
            links.setdefault(int(m.group('id')), []).append(
                (name, m.start(), m.end(), m.group('label'), text)
            )
    result = []
    for target_id, found in links.items():
        if len(found) < 2:
            continue
        retargeted = set()
        # only the links to a waypoint or a route: one to an image, an outing...
        # named as a waypoint is the contributor's choice
        if len({name_key(label) for _, _, _, label, _ in found}) > 1:
            for name, start, end, label, _ in found:
                if types[(name, start)] not in TARGET_TYPES:
                    continue
                other = _named_other(index, label, target_id, neighbours, points)
                if other is None:
                    continue
                retargeted.add((name, start))
                # the words name first a waypoint never linked (`NOT_TARGETS`):
                # the link is neither moved (nor to a namesake ranked after it)
                # nor removed as a duplicate, it is left as it is
                if index.targets[other].waypoint_type in NOT_TARGETS:
                    continue
                result.append(
                    Suggestion(
                        action=RETARGET,
                        field=name,
                        start=start,
                        end=end,
                        matched=label,
                        key=name_key(label),
                        target_id=other,
                        rule='retarget',
                        level=CHECK,
                        associated=other in neighbours,
                        current_target_id=target_id,
                    )
                )
        # in plain text (or a heading): the tables, pitch lines and lists
        # are read row by row
        free = [
            link
            for link in found
            if (link[0], link[1]) not in retargeted
            and context(link[4], link[1]) in ('text', 'heading')
        ]
        if len(free) < 2:
            continue
        kept = choose(free)
        removed = [link for link in free if link is not kept]
        first = removed[0]
        result.append(
            Suggestion(
                action=REMOVE,
                field=first[0],
                start=first[1],
                end=first[2],
                matched=first[3],
                key=name_key(first[3]),
                target_id=target_id,
                rule='duplicate',
                level=HIGH,
                mentions=[[f, s, e] for f, s, e, _, _ in removed],
            )
        )
    return result


def _named_other(index, label, target_id, neighbours, points):
    """Return the document associated or nearest whose name the words of a link are."""
    candidates = index.candidates(name_key(label))
    if not candidates or target_id in candidates:
        return None
    best = None
    for other in candidates:
        hop = neighbours.get(other)
        if hop is not None:
            rank = (0, hop)
        else:
            dist = distance_km(points, index.point(other))
            if dist is None or dist > NEAR_KM:
                continue
            rank = (1, dist)
        if best is None or rank < best[0]:
            best = (rank, other)
    return None if best is None else best[1]
