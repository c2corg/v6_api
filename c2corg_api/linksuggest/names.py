"""The names of the waypoints and routes, folded as they are looked up in the texts.

Ported from the prototype (scripts/link-suggestions/probe.py), rules unchanged:
see docs/link-suggestions.md for why each one is there. A name is folded word
by word (lower case, no accent, `ß` -> `ss`...) and its words joined by one
space: a key. The texts are folded the same way, so a key is looked up as a
run of words.
"""

import re
import unicodedata

from c2corg_api.partners import places

# the text fields of the locales analysed, in the order of the page (the
# title and title_prefix are not texts): the summary first
TEXT_FIELDS = {
    'documents_locales': ('summary', 'description'),
    'routes_locales': (
        'remarks',
        'gear',
        'route_history',
        'slope',
        'slackline_anchor1',
        'slackline_anchor2',
    ),
    'waypoints_locales': ('access', 'access_period'),
}
# the text fields of the outings and accident reports: not analysed, but
# their texts tell how the names are written (see capitalization rates)
OTHER_TEXT_FIELDS = {
    'outings_locales': (
        'participants',
        'access_comment',
        'weather',
        'timing',
        'conditions',
        'avalanches',
        'hut_comment',
        'route_description',
    ),
    'xreports_locales': (
        'conditions',
        'training',
        'motivations',
        'group_management',
        'risk',
        'time_management',
        'safety',
        'reduce_impact',
        'increase_impact',
        'modifications',
        'other_comments',
        'place',
        'route_study',
    ),
}
# the documents whose texts are analysed (the collaborative ones: not the
# personal articles), and those linked: waypoints and routes
SOURCE_TYPES = ('r', 'w', 'c', 'b', 'a')
TARGET_TYPES = ('w', 'r')
# the profiles of the users: neither analysed nor linked, nor their links counted
# twice (the links to remove or retarget)
PROFILE_TYPE = 'u'

LINK_TYPE_LETTERS = {
    'routes': 'r',
    'waypoints': 'w',
    'outings': 'o',
    'articles': 'c',
    'books': 'b',
    'areas': 'a',
    'xreports': 'x',
    'images': 'i',
    'maps': 'm',
    'profiles': 'u',
    'summits': 'w',
    'huts': 'w',
    'parkings': 'w',
    'sites': 'w',
    'products': 'w',
    'users': 'u',
}

# inline code, between one to three `, with fewer of them in it
_INLINE_CODE = (
    r'(?<!`)```(?!`)(?:[^`]|(?<!`)`{1,2}(?!`))+```(?!`)'
    r'|(?<!`)``(?!`)(?:[^`]|(?<!`)`(?!`))+``(?!`)'
    r'|`[^`]*`'
)
# what is not plain text: the links (their label is linked already), URLs, images,
# videos, code
# Linear in the length of the text: no part scans over the opening of another
# one, so that a text of unclosed openings (`[[[[...`) costs no more than any
# other (the editor sends its texts as they are typed).
NOT_TEXT_RE = re.compile(
    r'\[\[(?:[^\[\]]|\[(?!\[))*\]\]'  # [[type/id|label]], a [ in the label
    r'|\[[^\[\]]*\]\((?:[^()]|\([^()]*\))*\)'  # [label](url), url(with parentheses)
    r'|<[^<>]*>'  # html
    r'|\[img[^\[\]]*\](?:[^\[]|\[(?!/?img\b))*\[/img\]|\[img[^\[\]]*/\]'
    r'|\[video\](?:[^\[]|\[(?!/?video\b))*\[/video\]'
    r'|https?://\S+|www\.\S+'
    r'|' + _INLINE_CODE,
    re.IGNORECASE | re.DOTALL,
)
# the blocks of code and the quotes, whose words are not the contributor's own
# text or are to be kept as they are: in HTML
_HTML_BLOCK_TAGS = frozenset({'pre', 'code', 'blockquote'})
# any tag, for one written in an attribute not to be read as a tag; the attributes
# are bounded, for the mask to stay linear
_HTML_TAG = (
    r'<(?P<close>/?)(?P<tag>[a-z][a-z0-9]*)\b'
    r'(?:[^<>"\']*(?:(?:"[^"]{0,200}"|\'[^\']{0,200}\')[^<>"\']*){0,10}>|[^<>]*>)'
)
_HTML_TAG_RE = re.compile(_HTML_TAG, re.IGNORECASE)
# out of the blocks, a tag written in inline code is none
_CODE_OR_TAG_RE = re.compile(_INLINE_CODE + '|' + _HTML_TAG, re.IGNORECASE)
# and in Markdown, line by line, as the parser of the site reads them
_LINE_RE = re.compile(r'[^\n]*\n|[^\n]+')
_ALERT_LINE_RE = re.compile(r' {0,3}!{2,4}(?!!)')
_PITCH_LINE_RE = re.compile(r' {0,3}[LR]#')
_LIST_LINE_RE = re.compile(r'\s*(?:[-*+]|\d+\.)\s')
# the ids: 18 digits at most, an int whatever the text (int() refuses more than
# 4300 digits); linear, as the mask: no part scans over the opening of another
# link
WIKILINK_RE = re.compile(
    r'\[\[(?P<type>[a-z]+)/(?P<id>\d{1,18})(?!\d)[^|\[\]]*\|'
    r'(?P<label>(?:[^\[\]]|\[(?!\[))+)\]\]'
)
SITE_URL_RE = re.compile(
    r'camptocamp\.org/(?P<type>[a-z]+)/(?P<id>\d{1,18})(?!\d)', re.IGNORECASE
)
WORD_RE = re.compile(r'[^\W_]+')
_TAGS_RE = re.compile(r'(?:<[^<>]*>)+')
_NOT_LINE_END_RE = re.compile(r'[^\r\n]')
# written by `mask`: white spaces for the patterns and str.split, but not ones that
# a text has. A name runs over none of them.
BLANK = '\x1f'  # over words: those on both sides of it do not go together
BLANK_TAG = '\x1e'  # over an HTML tag: they do ("glacier <b>Diablons</b>")

# names which are words of every day, or which designate no single place: never
# suggested alone (completed from the most frequent matches of the first runs)
GENERIC_KEYS = set(
    """
    refuge cabane rifugio hutte capanna lac lago see col colle passo pass
    parking park parkplatz sommet cime pic pointe tour gite abri bivouac bivacco
    depart arrivee sortie entree village pont chapelle eglise croix source
    cascade grotte ecole site falaise secteur couloir face arete voie normale
    directe variante integrale traversee boucle combe vallon plateau balcon
    belvedere est ouest nord sud centrale principale haut bas grand grande petit
    petite vieux neuf
    """.split()
)
# route titles which are no names (route type, side): ignored unless with their title
# prefix
_DIRECTION = r'(nord|sud|est|ouest|north|south|east|west|[nsewo]{1,3})'
GENERIC_ROUTE_TITLE_RE = re.compile(
    r'^(voie |via |la |le |l |el |il |lo |die |der |das )*'
    r'(normale?|directe?|classique|integrale|traversee|travesia|traversata|couloir|corredor|canale|canal|combe|'
    r'face|cara|parete|paret|wand|flanke|arete|arista|aresta|cresta|cresta|grat|versant|vertiente|versante|'
    r'vessant|pilier|eperon|espolon|sperone|variante|facette|crete|pente|pendio|pala|rampe|goulotte|dalle|'
    r'boucle|tour|ascension|montee|descente|itineraire|'
    r'route|ruta|ordinaria|standard|normalweg|normal|voie|via|' + _DIRECTION + r')'
    r'(( |-)('
    + _DIRECTION
    + r'|droite|gauche|directe?|classique|normale?|integrale|principale|centrale|'
    r'sommet|de|du|des|d|la|le|del|de la|dal|della|>|w|nw|sw))*$'
)
# a route title starting so names a place, not the route: "Par le vallon de Planaval",
# "Depuis Arolla"
ROUTE_TITLE_PLACE_RE = re.compile(
    r'^(par|depuis|de|du|des|d|via|da|dal|dalla|dai|por|per|pel|pels|desde|von|vom|ab|uber|ueber|from|'
    r'en|aus|traversee|travesia|traversata|tour|boucle|circuit) '
)

# the nouns of the features of the mountains: a name right after one of another kind
# names that feature ("glacier des Diablons", "cabane du Mont Fort"), not the target
FEATURE_CLASSES = {
    'summit': (
        'pic pico pica pics punta pointe pte aiguille aig aguja agulla mont monte '
        'mount tete testa dent becca bec cima cime piz pizzo tuc tuca tossal puig '
        'sommet gipfel horn'
    ),
    'hut': (
        'refuge ref rifugio rif refugio refugi cabane cab capanna hutte huette hut '
        'bivouac bivacco abri gite chalet'
    ),
    'lake': 'lac lacs lago laghi ibon ibones estany estanys see',
    'pass': (  # nosec B105: a mountain pass
        'col colle coll collado collada passo pas port puerto forcla fenetre breche '
        'bocchetta joch pass sattel'
    ),
    'access': 'village hameau station gare parking',
    'other': (
        'glacier ghiacciaio gletscher glaciar vallon valle vallee val vallee combe '
        'cirque circo barrage pont torrent ruisseau riu rio bisse foret bois cascade '
        'source plateau alpage alpe tsa creux granges grange chalets massif crete '
        'cresta arete arista aresta face cara parete couloir canal canale corredor '
        'vertiente versant versante lago grotte gouffre plan pierre rocher roc chemin '
        'sentier route piste tunnel tunel boca hospital hospice vall glacionevato '
        'nevato bergerie camping ts telesiege telecabine telepherique teleski'
    ),
    'climbing': 'falaise pared secteur sector site paroi',
}
FEATURE_NOUNS = {w: c for c, words in FEATURE_CLASSES.items() for w in words.split()}
WAYPOINT_CLASS = {
    'summit': 'summit',
    'hut': 'hut',
    'shelter': 'hut',
    'gite': 'hut',
    'bivouac': 'hut',
    'base_camp': 'hut',
    'lake': 'lake',
    'pass': 'pass',  # nosec B105: a mountain pass
    'access': 'access',
    'locality': 'access',
    'climbing_outdoor': 'climbing',
}
PARTICLES = set(
    'de du des d la le les l del della dello dei degli di da dal dels deth dera der '
    'den'.split()
)
# a route title starting with one of these nouns names the place ("Combe de Drone",
# "Pas de la Mort"), but these, which are the routes themselves ("Couloir du
# Gardien", "Arete Gallet")
ROUTE_NOUNS = set(
    (
        'couloir arete arista aresta cresta face cara parete canal canale corredor '
        'goulotte pilier eperon espolon dalle diedre voie via'
    ).split()
)
# a target farther than this from a document it is not associated with nor near is not
# suggested
FAR_MAX_KM = 30

MAX_KEY_WORDS = 10
MIN_KEY_CHARS = 4


def fold_word(word):
    """Fold one word as places.full_key folds a name.

    Lower case, no accent, ae/oe/ue -> a/o/u.
    """
    text = word.lower()
    for char, spelled in places._MULTI:
        text = text.replace(char, spelled)
    text = text.translate(places._TABLE)
    if not text.isascii():
        text = ''.join(
            c
            for c in unicodedata.normalize('NFD', text)
            if not unicodedata.combining(c)
        )
    return text


# German compounds written in one or two words: Riedbergerhorn, Riedberger Horn
_SUFFIX_RE = re.compile(
    r'^(.{{3,}}?)({})$'.format(
        '|'.join(sorted(places._SUFFIXES, key=len, reverse=True))
    )
)


def name_key(name):
    """Return the key of a name.

    Folded words, no text in brackets, no elevation at the end.
    """
    name = re.sub(r'\([^)]*\)', ' ', name or '')
    words = [fold_word(w) for w in WORD_RE.findall(name)]
    while words and re.fullmatch(r'\d+m?', words[-1]):
        words.pop()
    return ' '.join(words)


def key_variants(key):
    """Return the other spellings of a key: a German compound in one or two words."""
    words = key.split()
    result = []
    m = _SUFFIX_RE.match(words[-1]) if words else None
    if m:
        result.append(' '.join(words[:-1] + [m.group(1), m.group(2)]))
    if len(words) >= 2 and words[-1] in places._SUFFIXES:
        result.append(' '.join(words[:-2] + [words[-2] + words[-1]]))
    return result


def _html_blocks(text):
    """Yield the HTML quotes and code, with those inside them: (start, end)."""
    opened = {}  # {tag: the starts of those not closed yet}
    m = _CODE_OR_TAG_RE.search(text)
    while m:
        tag = (m.group('tag') or '').lower()
        if tag in _HTML_BLOCK_TAGS:
            starts = opened.setdefault(tag, [])
            if not m.group('close'):
                starts.append(m.start())
            elif starts:
                yield starts.pop(), m.end()
        pattern = _HTML_TAG_RE if any(opened.values()) else _CODE_OR_TAG_RE
        m = pattern.search(text, m.end())


def _markdown_blocks(text):
    """Yield the lines of the quotes and of the indented code: (start, end).

    A quote runs to the next blank line, heading or pitch line, its following
    lines with or without `>`. Indented code starts after a blank line or a
    heading, one level (4 spaces) deeper than the text around it: that of the
    item, in a list. The lines of an alert banner are read without their `!!`.
    """
    block = None  # the block the line before belongs to
    alert = None  # the marks of the alert banner (`!!`), None out of one
    level = 0  # the depth of the list, 0 out of a list
    start = 0
    for line in _LINE_RE.findall(text):
        end = start + len(line)
        if block not in ('quote', 'pitch') or alert:
            mark = _ALERT_LINE_RE.match(line)
            marks = mark.group().strip() if mark else None
            if marks != alert:
                block, alert, level = None, marks, 0
            if mark:
                line = line[mark.end() :]
        words = line.lstrip()
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip())
        if not words:
            block = None
        elif line.startswith('#'):
            block, level = None, 0
        elif _PITCH_LINE_RE.match(line):
            block, level = 'pitch', 0
        elif block in (None, 'code') and indent >= 4 * (level + 1):
            block = 'code'
        elif block not in ('quote', 'pitch'):
            if block != 'text':
                level = min(level, indent // 4)
            if words.startswith('>') and indent < 4 * (level + 1):
                block = 'quote'
            else:
                if _LIST_LINE_RE.match(line) and (level or block != 'text'):
                    level = min(level, indent // 4) + 1
                block = 'text'
        if block in ('quote', 'code'):
            yield start, end
        start = end


def not_text_spans(text):
    """Return the parts of a text whose names get no link: [(start, end)].

    The links, URLs, images, videos, code and quotes; in order, apart from each
    other.
    """
    html = _merge(_html_blocks(text))
    # what is in the HTML blocks is no Markdown
    markdown = _blank(text, html, 'x')
    return _merge(
        [m.span() for m in NOT_TEXT_RE.finditer(text)]
        + html
        + list(_markdown_blocks(markdown))
    )


def _merge(spans):
    """Return the spans in order, those which overlap or touch merged."""
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _blank(text, spans, char):
    """Write a character over the spans (merged), but over their line ends."""
    parts, last = [], 0
    for start, end in spans:
        parts += text[last:start], _NOT_LINE_END_RE.sub(char, text[start:end])
        last = end
    return ''.join(parts) + text[last:]


def _is_tags(part):
    """Tell whether a part is HTML tags only: no word, nor a block, even empty."""
    return (
        part[0] == '<'
        and _TAGS_RE.fullmatch(part) is not None
        and not any(_html_blocks(part))
    )


def mask(text):
    """Blank out what is not plain text, keeping the offsets and the line ends."""
    spans = not_text_spans(text)
    # a tag alone; a block is one span with its tags
    tags = [(start, end) for start, end in spans if _is_tags(text[start:end])]
    return _blank(_blank(text, spans, BLANK), tags, BLANK_TAG)


def linked_targets(text):
    """Return the ids of the documents linked in a text."""
    ids = {int(m.group('id')) for m in WIKILINK_RE.finditer(text)}
    ids |= {int(m.group('id')) for m in SITE_URL_RE.finditer(text)}
    return ids


def tokens(text):
    """Return the words of a text: (folded, start, end)."""
    return [(fold_word(m.group()), m.start(), m.end()) for m in WORD_RE.finditer(text)]
