"""Prototype: the waypoints named by a generic word ("du parking", "au refuge") in the texts of documents.

When a document has exactly one associated waypoint of a kind, a generic word for that kind, with a
definite article ("du parking", "au refuge", "le sommet", "dal rifugio"), most likely means that waypoint:
it is suggested as `du [[waypoints/ID|parking]]`, to the moderators (not automatically).

    uv run --no-project --python 3.13 --with 'psycopg[binary]' python scripts/link-suggestions/generic.py \
        --dsn postgresql://postgres:test@localhost:5432/c2corg --out /tmp/ls

Writes `generic.csv` (one row per locale and kind: the first mention) and a summary on stdout. Reuses the
reading of the texts of probe.py (same documents: not the outings nor the accident reports).
"""

import argparse
import collections
import csv
import importlib.util
import pathlib
import re

import psycopg

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('probe', HERE / 'probe.py')
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

# the kinds of waypoints, their types, and their generic words by language (folded: no accent, lower case)
KINDS = {
    'parking': {
        'types': {'access'},
        'words': {
            'fr': 'parking', 'it': 'parcheggio', 'es': 'aparcamiento|parking', 'ca': 'aparcament|parking',
            'de': 'parkplatz', 'en': 'car park|parking|parking lot',
        },
    },
    'hut': {
        'types': {'hut'},
        'words': {
            'fr': 'refuge|cabane', 'it': 'rifugio|capanna', 'es': 'refugio', 'ca': 'refugi',
            'de': 'hutte|huette', 'en': 'hut|refuge',
        },
    },
    'summit': {
        'types': {'summit'},
        'words': {'fr': 'sommet', 'it': 'vetta|cima', 'es': 'cumbre|cima', 'ca': 'cim', 'de': 'gipfel', 'en': 'summit'},
    },
    'pass': {
        'types': {'pass'},
        'words': {'fr': 'col', 'it': 'colle|passo', 'es': 'collado|puerto', 'ca': 'coll|collada', 'de': 'pass|joch', 'en': 'col|pass'},
    },
    'lake': {
        'types': {'lake'},
        'words': {'fr': 'lac', 'it': 'lago', 'es': 'lago|ibon', 'ca': 'estany', 'de': 'see', 'en': 'lake'},
    },
    'shelter': {
        'types': {'shelter', 'bivouac'},
        'words': {'fr': 'abri|bivouac', 'it': 'bivacco', 'es': 'vivac', 'ca': 'bivac', 'de': 'biwak', 'en': 'bivouac|shelter'},
    },
}

# a definite article or a preposition with one, right before the word
ARTICLES = {
    'fr': r"le|la|l|du|au|depuis le|depuis la|depuis l",
    'it': r"il|la|l|lo|al|alla|allo|dal|dalla|dallo|del|della|dello|nel|nella",
    'es': r"el|la|al|del|desde el|desde la",
    'ca': r"el|la|l|al|del|des del|des de la",
    'de': r"der|die|das|dem|den|des|vom|zum|zur|am|beim|im",
    'en': r"the",
}
# words right after it that make it another one ("le col suivant", "du parking de la gare", "du refuge Elisabetta")
NOT_AFTER = (
    r"de|du|des|d|di|del|della|dello|dei|delle|dal|von|vom|of|"
    r"suivant|suivante|precedent|precedente|voisin|voisine|secondaire|inferieur|superieur|intermediaire|"
    r"principal|principale|suivants|nord|sud|est|ouest|n|s|e|w|o|ne|nw|se|sw|no|so|"
    r"successivo|precedente|superiore|inferiore|siguiente|anterior|superior|inferior|seguent|"
    r"next|previous|upper|lower|ou|o|or|oder|et|e|y|i|and|und|ci|sotto|sopra"
)


def patterns():
    """Return {(kind, lang): compiled regex} on the folded text, the word in group 'w'."""
    result = {}
    for kind, spec in KINDS.items():
        for lang, words in spec['words'].items():
            result[(kind, lang)] = re.compile(
                rf"(?<![\w])(?:{ARTICLES[lang]})(?:\s+|')(?P<w>{words})(?![\w])(?!\s*['’]?\s*(?:{NOT_AFTER})\b)"
                r"(?!\s*[A-Z])"
            )
    return result


# how far back a place of the same kind, named, takes the generic word for itself
ANAPHORA_CHARS = 250


def named_before(masked, start, kind, target_names):
    """Tell whether a place of this kind is named just before (not the target): "le lac de Ciomfu. ... du lac"."""
    window = masked[max(0, start - ANAPHORA_CHARS):start]
    words = '|'.join(w for ws in KINDS[kind]['words'].values() for w in ws.split('|'))
    for m in re.finditer(
        rf"(?i:\b(?:{words})s?\b)\s+(?:(?i:de la|de l|del|de|du|des|d|di|dal|della|dello|des|deth|dera)\s*['’]?\s*)?"
        rf"(?P<name>[A-Z][\w’'-]+(?:\s+[A-Z][\w’'-]+)*)"
        rf"|(?P<name2>[A-Z][\w’'-]+)\s+(?i:{words})\b",
        window,
    ):
        name = probe.name_key(m.group('name') or m.group('name2'))
        if name and not any(name in t or t.endswith(name) for t in target_names):
            return True
    return False


def fold_text(text):
    """Fold the text letter by letter (same length, so the offsets stay)."""
    return ''.join(probe.fold_word(c) if len(probe.fold_word(c)) == 1 else c for c in text)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dsn', default='postgresql://postgres:test@localhost:5432/c2corg')
    parser.add_argument('--out', default='/tmp/link-suggestions')
    args = parser.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    pats = patterns()
    stats = collections.Counter()
    with psycopg.connect(args.dsn) as conn:
        data = probe.Data(conn)
        cur = conn.cursor()
        cur.execute("select document_id, waypoint_type from guidebook.waypoints")
        wtype = dict(cur.fetchall())
        rows = []
        for doc_id, doc_type, lang, fields in probe.load_locales(conn):
            if lang not in ARTICLES:
                continue
            assoc = [n for n in data.assoc.get(doc_id, ()) if n in wtype and n != doc_id]
            linked = set()
            for text in fields.values():
                linked |= probe.linked_targets(text)
            for kind, spec in KINDS.items():
                if (kind, lang) not in pats:
                    continue
                # "jusqu'au sommet" in a route is its own summit, which its title already shows
                if kind == 'summit' and doc_type == 'r':
                    continue
                targets = [n for n in assoc if wtype[n] in spec['types']]
                if len(targets) != 1:
                    if len(targets) > 1:
                        stats[f'{kind}: several associated'] += 1
                    continue
                target = targets[0]
                if target in linked:
                    stats[f'{kind}: already linked'] += 1
                    continue
                # its name written in the text: the name is suggested (probe.py), not the generic word
                names = {probe.name_key(t) for t in data.titles.get(target, {}).values()}
                for field, text in fields.items():
                    masked = probe.mask(text)
                    # the case of the original text, the letters of the folded one
                    folded = fold_text(masked)
                    lowered = ''.join(f.lower() if o.isalpha() else f for f, o in zip(folded, masked))
                    m = pats[(kind, lang)].search(lowered)
                    if m and not re.match(r'\s*[A-Z]', masked[m.end():]):
                        start, end = m.start('w'), m.end('w')
                        if named_before(masked, start, kind, names):
                            stats[f'{kind}: another one named just before'] += 1
                            break
                        rows.append({
                            'source_id': doc_id, 'source_type': doc_type, 'lang': lang, 'field': field,
                            'kind': kind, 'word': text[start:end], 'target_id': target,
                            'target_title': probe.title_of(data, target),
                            'name_in_text': any(n and n in ' '.join(w for w, _, _ in probe.tokens(masked)) for n in names),
                            'excerpt': probe.excerpt(text, start, end),
                        })
                        break
    with open(out / 'generic.csv', 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    by_kind = collections.Counter((r['kind'], r['name_in_text']) for r in rows)
    print(f'{len(rows)} suggestions in {len({r["source_id"] for r in rows})} documents')
    for (kind, named), n in sorted(by_kind.items()):
        print(f'  {kind}{" (name also in the text)" if named else ""}: {n}')
    for k, v in sorted(stats.items()):
        print(f'  skipped, {k}: {v}')


if __name__ == '__main__':
    main()
