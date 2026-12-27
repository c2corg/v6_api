"""Find the names of the index in a text, and the target each one names.

Ported from the prototype (scripts/link-suggestions/probe.py), rules unchanged.
The modes, from the most to the least reliable:

- `assoc`: the target is associated with the document, or one hop away;
- `near`: within NEAR_KM of the document or of one of its associated documents;
- `far`: within FAR_MAX_KM, only when its name designates a single document.
"""

import collections
import re

from c2corg_api.linksuggest.index import distance_km, title_key
from c2corg_api.linksuggest.names import (
    BLANK,
    BLANK_TAG,
    FAR_MAX_KM,
    FEATURE_NOUNS,
    GENERIC_KEYS,
    MAX_KEY_WORDS,
    PARTICLES,
    ROUTE_NOUNS,
    WAYPOINT_CLASS,
    key_variants,
    mask,
    tokens,
)
from c2corg_api.partners import places

NEAR_KM = 10
# a name mostly written in lower case in all the texts (the capitalization
# rate) is a word of every day (neige, chemin, plan...): never suggested, but
# where it is clearly written as a name (see `_written_as_name`)
MIN_CAP_RATE = 0.5
# the waypoint types that are never a target (see `match`): a virtual
# waypoint is rarely the place a text means, a local product never
NOT_TARGETS = frozenset({'virtual', 'local_product'})

_BREAK_RE = re.compile(r'[.;!?\n()' + BLANK + ']')
_SENTENCE_END = '.!?\n:*#-|>'
_GENERIC_WORDS = set(places._GENERIC.split())
# not significant in a name (with the generic keys, in French): "Cara Este",
# "Normal Route" are the face, the route of any mountain
_NOT_SIGNIFICANT = (
    _GENERIC_WORDS
    | GENERIC_KEYS
    | PARTICLES
    | set('norte sur este oeste ovest ost north south east west normal'.split())
    | set('n s e w o ne nw no se sw so'.split())
)


def spans(index, masked):
    """Return the names of the index in a text, the longest first.

    Each one: (start, end, key, capitalized, sentence_start, noun_before, longer).
    Those found already for the batch of the text, if so (`Index.spans`).
    """
    found = getattr(index, 'spans', {}).get(masked)
    return found if found is not None else _spans(index.index, masked)


def _spans(keys, masked):
    words = tokens(masked)
    i = 0
    while i < len(words):
        found = None
        for n in range(min(MAX_KEY_WORDS, len(words) - i), 0, -1):
            span = words[i : i + n]
            # a name does not run over a sentence, a line or a blanked part
            between = masked[span[0][2] : span[-1][1]]
            if BLANK_TAG in between or _BREAK_RE.search(between):
                continue
            key = ' '.join(w for w, _, _ in span)
            if key in keys:
                found = (n, key)
                break
        if not found:
            i += 1
            continue
        n, key = found
        start, end = words[i][1], words[i + n - 1][2]
        before = masked[:start].rstrip()
        sentence_start = not before or before[-1] in _SENTENCE_END
        # capitalized: one of its words which is not an article or generic
        # word starts upper case
        capitalized = any(
            masked[s].isupper()
            for w, s, _ in words[i : i + n]
            if w not in _GENERIC_WORDS
        )
        # the noun before (past the particles)
        k = i - 1
        while (
            k >= 0
            and words[k][0] in PARTICLES
            and not _BREAK_RE.search(masked[words[k][2] : words[k + 1][1]])
        ):
            k -= 1
        noun_before = None
        if k >= 0 and not _BREAK_RE.search(masked[words[k][2] : start]):
            noun_before = words[k][0]
        # part of a longer name: the next word capitalized, or after one or two
        # particles ("Plan de l'Are", "Col de la Maya")
        longer = False
        k, last = i + n, end
        while k < len(words) and k < i + n + 3:
            w, s, e = words[k]
            if masked[last:s].strip(" '’-" + BLANK_TAG):
                break
            if w not in PARTICLES:
                longer = masked[s].isupper() and (
                    k == i + n or len(key.split()) == 1 or masked[end] == '-'
                )
                break
            k, last = k + 1, e
        # or the word before capitalized ("Hautes Vannes")
        if i > 0:
            w, s, e = words[i - 1]
            gap = masked[e:start]
            before_prev = masked[:s].rstrip()
            prev_sentence_start = not before_prev or before_prev[-1] in _SENTENCE_END
            if (
                gap in (' ', '-')
                and masked[s].isupper()
                and w not in PARTICLES
                and w not in FEATURE_NOUNS
                and not prev_sentence_start
            ):
                longer = True
        yield start, end, key, capitalized, sentence_start, noun_before, longer
        i += n


def _written_as_name(key, capitalized, sentence_start, before):
    """Tell whether a mention is a name, however the other texts write it.

    Capitalized within a sentence and a line (`before`: the text before it),
    with two words or more that are neither articles, generic nor directions:
    "l'Escalier croulant", a route that most outings write in lower case. One
    such word is not enough ("le Grand Plan").
    """
    if not capitalized or sentence_start:
        return False
    # `sentence_start` does not see the end of a line without punctuation
    if before.rstrip(' \t').endswith('\n'):
        return False
    return sum(w not in _NOT_SIGNIFICANT for w in key.split()) >= 2


def match(index, doc_id, text, cap_rates, lang=None, neighbours=None, points=None):
    """Return the mentions of targets in a text: one dict per mention, in order."""
    if neighbours is None:
        neighbours = index.neighbours(doc_id)
    if points is None:
        points = index.references(doc_id, neighbours)
    result = []
    masked = mask(text)
    for start, end, key, capitalized, sentence_start, noun_before, longer in spans(
        index, masked
    ):
        if longer:
            continue
        everyday = cap_rates.get(key, 1.0) < MIN_CAP_RATE
        if everyday and not _written_as_name(
            key, capitalized, sentence_start, masked[:start]
        ):
            continue
        candidates = index.candidates(key)
        n_candidates = sum(1 for t in candidates if t != doc_id)
        best = None
        for target, variant in candidates.items():
            if target == doc_id:
                continue
            hop = neighbours.get(target)
            dist = distance_km(points, index.point(target))
            # a document named so only in another language than the text's
            # loses to one named so in it: "Aiguille du Midi" in a French text
            # is the summit, not the cable car (whose English title is it)
            title = index.targets[target].title(lang)
            own = title_key(title) if title is not None else None
            other_lang = int(
                bool(lang)
                and own is not None
                and key
                not in {own, re.sub(places._PREFIX, '', own), *key_variants(own)}
                and variant not in ('prefixed', 'route_title')
            )
            if hop is not None:
                mode, rank = 'assoc', (other_lang, 0, hop, dist or 0)
            elif dist is not None and dist <= NEAR_KM:
                mode, rank = 'near', (other_lang, 1, 0, dist)
            else:
                mode, rank = 'far', (other_lang, 2, 0, 1e9 if dist is None else dist)
            # a name right after the noun of another kind of feature names
            # that feature ("glacier des Diablons")
            noun_class = FEATURE_NOUNS.get(noun_before)
            target_doc = index.targets[target]
            if (
                noun_class
                and target_doc.doc_type == 'w'
                and noun_class != WAYPOINT_CLASS.get(target_doc.waypoint_type)
            ):
                continue
            # a route title right after such a noun ("sentier d'Orjobet")
            # names the place
            if (
                noun_class
                and variant == 'route_title'
                and noun_before not in ROUTE_NOUNS
            ):
                continue
            if mode == 'far' and dist is not None and dist > FAR_MAX_KM:
                continue
            # a name mostly in lower case elsewhere: only associated or near
            if everyday and mode == 'far':
                continue
            # a route title alone only near the document
            if variant == 'route_title' and mode == 'far':
                continue
            # a short name mostly names the hut, the valley... of the same
            # name: only for a document directly associated
            if variant == 'short' and hop != 1:
                continue
            # a name of several documents, none associated nor near
            if mode == 'far' and n_candidates > 1:
                continue
            if best is None or rank < best[0]:
                best = (rank, target, variant, mode, dist)
        if best is None:
            continue
        _, target, variant, mode, dist = best
        # nor linked to a namesake ranked after it (`NOT_TARGETS`)
        if index.targets[target].waypoint_type in NOT_TARGETS:
            continue
        result.append(
            {
                'target_id': target,
                'variant': variant,
                'mode': mode,
                'distance_km': None if dist is None else round(dist, 1),
                'capitalized': capitalized,
                'start': start,
                'end': end,
                'matched': text[start:end],
                'key': key,
                'associated': neighbours.get(target) == 1,
            }
        )
    return result


def count_capitalized(index, text, counts):
    """Add the mentions of a text to the counts of the capitalization rates.

    counts: {key: [capitalized, total]}; the starts of sentences tell nothing.
    """
    for _, _, key, capitalized, sentence_start, _, _ in spans(index, mask(text)):
        if sentence_start:
            continue
        count = counts[key]
        count[0] += capitalized
        count[1] += 1


def cap_rate(capitalized, total):
    """Return the rate of a key: few occurrences tell little, one in two is enough."""
    return (capitalized + 1) / (total + 2)


def new_counts():
    return collections.defaultdict(lambda: [0, 0])
