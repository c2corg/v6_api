"""The suggestions of one locale: the links to add or retarget.

- `add`: a mention of a waypoint or route without a link, each mention of the
  text (its document may be linked elsewhere in it: `linked`), the one to link
  if only one is marked `main` (see `choose`); or a generic word ("du parking")
  naming the only associated waypoint of its kind;
- `retarget`: among the links of a waypoint or route linked several times with
  different words, one whose words are the name of another document associated
  or near: probably meant that one.

Each suggestion has a rule (the group whose quality is measured) and a level,
`high` or `check`. See docs/link-suggestions.md.
"""

import re
from dataclasses import dataclass

from c2corg_api.linksuggest.index import distance_km
from c2corg_api.linksuggest.matching import NEAR_KM, NOT_TARGETS, match
from c2corg_api.linksuggest.names import (
    BLANK,
    LINK_TYPE_LETTERS,
    PROFILE_TYPE,
    SITE_URL_RE,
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
# 8: every mention suggested, of the documents linked already too; no more
#    duplicate link to remove
RULES_VERSION = 8

HIGH = 'high'
CHECK = 'check'
ADD = 'add'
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
_ARTICLE_WORDS = frozenset(
    word for words in ARTICLES.values() for word in re.split(r'[| ]', words)
)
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
    """A link to add or retarget in a locale."""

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
    # add: its document is linked already, somewhere in the locale
    linked: bool = False
    # add: the mention of its document to link if only one is
    main: bool = True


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
    """Return the mention to link when a document is linked once.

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
    named = set()
    for name, text in fields.items():
        for m in match(index, doc_id, text, cap_rates, lang, neighbours, points):
            target_id = m['target_id']
            if key_levels.get(m['key']) == BLOCK:
                continue
            named.add(target_id)
            rule, level = rule_of(
                m['mode'], m['variant'], index.targets[target_id].waypoint_type
            )
            suggestions.append(
                Suggestion(
                    action=ADD,
                    field=name,
                    start=m['start'],
                    end=m['end'],
                    matched=m['matched'],
                    key=m['key'],
                    target_id=target_id,
                    rule=rule,
                    level=level,
                    associated=m['associated'],
                    distance_km=m['distance_km'],
                    capitalized=m['capitalized'],
                )
            )
    # the generic words follow the moderators' levels of their names too, and
    # leave the words of a name to it
    taken = {(s.field, i) for s in suggestions for i in range(s.start, s.end)}
    suggestions += [
        s
        for s in generic_words(index, doc_id, doc_type, lang, fields, named, neighbours)
        if key_levels.get(s.key) != BLOCK
        and not any((s.field, i) in taken for i in range(s.start, s.end))
    ]
    for s in suggestions:
        if key_levels.get(s.key) == CHECK:
            s.level = CHECK
    _mark(suggestions, fields, linked)
    return suggestions + retargets(index, fields, neighbours, points)


def _mark(suggestions, fields, linked):
    """Set `linked` and `main` of the links to add.

    `main`: one mention per document, a `high` one if any.
    """
    by_target = {}
    for s in suggestions:
        s.linked = s.target_id in linked
        s.main = False
        by_target.setdefault(s.target_id, []).append(s)
    for found in by_target.values():
        choose_main(
            [(s.field, s.start, s.end, fields[s.field], s) for s in found]
        ).main = True


def choose_main(mentions):
    """Return the main suggestion of a document: a `high` one if any.

    mentions: [(field, start, end, text, suggestion)] in the order of the page.
    """
    return choose([m for m in mentions if m[4].level == HIGH] or mentions)[4]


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
        # an article at the start of a sentence is no name ("Du parking, ...")
        if fold_word(m.group('name2') or '') in _ARTICLE_WORDS:
            continue
        name = name_key(m.group('name') or m.group('name2'))
        if name and not any(name in t or t.endswith(name) for t in names):
            return True
    return False


def _linked_by_name(fields, target, lang, generic):
    """Tell whether a document is linked with other words than the generic ones.

    Or by its address, whatever its words. generic: the pattern of these words,
    an article before them or not ("le parking").
    """
    pattern = rf"(?:(?:{ARTICLES[lang]})(?:\s+|['’]))?(?:{generic})"
    for text in fields.values():
        if any(int(m.group('id')) == target for m in SITE_URL_RE.finditer(text)):
            return True
        for m in WIKILINK_RE.finditer(text):
            words = _fold_text(m.group('label')).strip().lower()
            if int(m.group('id')) == target and not re.fullmatch(pattern, words):
                return True
    return False


def generic_words(index, doc_id, doc_type, lang, fields, named, neighbours):
    """Return the suggestions of generic words.

    Generic words name the only associated waypoint of a kind, unless the text
    names it (`named`: without a link), with a link or not.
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
        if len(targets) != 1 or targets[0] in named:
            continue
        target = targets[0]
        if _linked_by_name(fields, target, lang, spec['words'][lang]):
            continue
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
        result += [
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
            )
            for name, start, end, text in mentions
        ]
    return result


def retargets(index, fields, neighbours, points):
    """Return the links to retarget, of the documents linked with several words."""
    links = {}  # {target: [(field, start, end, label)]}
    types = {}  # {(field, start): type letter} of each link
    for name, text in fields.items():
        for m in WIKILINK_RE.finditer(text):
            letter = LINK_TYPE_LETTERS.get(m.group('type'))
            if letter in (None, PROFILE_TYPE):
                continue
            types[(name, m.start())] = letter
            links.setdefault(int(m.group('id')), []).append(
                (name, m.start(), m.end(), m.group('label'))
            )
    result = []
    for target_id, found in links.items():
        if len({name_key(label) for *_, label in found}) < 2:
            continue
        for name, start, end, label in found:
            # only the links to a waypoint or a route: one to an image, an
            # outing... named as a waypoint is the contributor's choice
            if types[(name, start)] not in TARGET_TYPES:
                continue
            other = _named_other(index, label, target_id, neighbours, points)
            # the words name first a waypoint never linked (`NOT_TARGETS`): the
            # link is not moved, nor to a namesake ranked after it
            if other is None or index.targets[other].waypoint_type in NOT_TARGETS:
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
