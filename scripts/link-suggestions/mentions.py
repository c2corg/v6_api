"""Study the links already written.

The same document linked several times, and which mention gets the link.

1. Duplicate links: per locale, the documents linked more than once (any type
   of document, wikilinks `[[type/id|label]]`), where (same field or not) and
   how far apart.
2. The mention linked: for each waypoint or route linked in a text where its
   name is also written elsewhere as plain text, is the link on the first
   mention, and what tells the linked mention from the others (field, heading,
   list, variant of the name...).

In the app container, with the capitalization rates written by probe.py:

    python scripts/link-suggestions/mentions.py --dsn ... \
        --cap-rates /tmp/ls/cap_rates.csv --out /tmp/mentions

Writes duplicates.csv and mentions.csv (one row per mention of a linked document).
"""

import argparse
import collections
import csv
import pathlib

from sqlalchemy import create_engine

from c2corg_api.linksuggest import load
from c2corg_api.linksuggest.analyse import context
from c2corg_api.linksuggest.matching import cap_rate, match
from c2corg_api.linksuggest.names import (
    LINK_TYPE_LETTERS,
    TEXT_FIELDS,
    WIKILINK_RE,
    name_key,
)

FIELD_ORDER = [f for fields in TEXT_FIELDS.values() for f in fields]


def excerpt(text, start, end, chars=60):
    return text[max(0, start - chars) : end + chars].replace('\n', ' ')


def in_parentheses(text, pos):
    before = text[:pos]
    return before.rfind('(') > before.rfind(')')


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--dsn', default='postgresql://postgres:test@postgresql:5432/c2corg'
    )
    parser.add_argument('--cap-rates', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(args.cap_rates, newline='') as f:
        cap = {
            r['key']: cap_rate(int(r['capitalized']), int(r['total']))
            for r in csv.DictReader(f)
        }

    dsn = args.dsn.replace('postgresql://', 'postgresql+psycopg2://', 1)
    with create_engine(dsn).connect() as conn:
        index = load.load_index(conn)
        # the documents analysed (not the outings nor the personal articles)
        locales = [
            (doc_id, doc_type, lang, {k: fields[k] for k in FIELD_ORDER if k in fields})
            for doc_id, doc_type, lang, _, fields in load.read_locales(conn)
        ]

    # 1. duplicate links
    dup = collections.Counter()
    with open(out / 'duplicates.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(
            [
                'source_id',
                'source_type',
                'lang',
                'target_type',
                'target_id',
                'links',
                'fields',
                'same_label',
                'min_gap_chars',
                'contexts',
                'labels',
            ]
        )
        for doc_id, doc_type, lang, fields in locales:
            links = collections.defaultdict(list)  # target -> [(field, start, label)]
            for field, text in fields.items():
                for m in WIKILINK_RE.finditer(text):
                    letter = LINK_TYPE_LETTERS.get(m.group('type'), '?')
                    links[(letter, int(m.group('id')))].append(
                        (field, m.start(), m.group('label'), context(text, m.start()))
                    )
            dup['locales'] += 1
            has = False
            for (letter, target), found in links.items():
                if len(found) < 2:
                    continue
                has = True
                n_fields = len({f for f, _, _, _ in found})
                gaps = [
                    b[1] - a[1]
                    for a, b in zip(found, found[1:], strict=False)
                    if a[0] == b[0]
                ]
                dup[f'pairs:{doc_type}'] += 1
                dup[f'extra_links:{doc_type}'] += len(found) - 1
                w.writerow(
                    [
                        doc_id,
                        doc_type,
                        lang,
                        letter,
                        target,
                        len(found),
                        n_fields,
                        len({name_key(lb) for _, _, lb, _ in found}) == 1,
                        min(gaps) if gaps else '',
                        '/'.join(c for _, _, _, c in found),
                        ' | '.join(lb for _, _, lb, _ in found)[:200],
                    ]
                )
            if has:
                dup[f'locales_with:{doc_type}'] += 1
    for k, v in sorted(dup.items()):
        print(f'{k}: {v}')

    # 2. which mention is linked
    stats = collections.Counter()
    with open(out / 'mentions.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(
            [
                'source_id',
                'source_type',
                'lang',
                'target_id',
                'rank',
                'mentions',
                'linked',
                'field',
                'field_rank',
                'pos',
                'context',
                'parentheses',
                'variant',
                'capitalized',
                'key_words',
                'matched',
                'excerpt',
            ]
        )
        for doc_id, doc_type, lang, fields in locales:
            targets = set()
            for text in fields.values():
                for m in WIKILINK_RE.finditer(text):
                    if LINK_TYPE_LETTERS.get(m.group('type')) in ('w', 'r'):
                        targets.add(int(m.group('id')))
            targets &= set(index.targets)
            if not targets:
                continue
            neighbours = index.neighbours(doc_id)
            points = index.references(doc_id, neighbours)
            for target in targets:
                mentions = []
                for field_rank, (field, text) in enumerate(fields.items()):
                    spans = []
                    plain = text
                    for m in reversed(list(WIKILINK_RE.finditer(text))):
                        if (
                            LINK_TYPE_LETTERS.get(m.group('type')) in ('w', 'r')
                            and int(m.group('id')) == target
                        ):
                            label = m.group('label')
                            plain = (
                                plain[: m.start()]
                                + label
                                + ' ' * (m.end() - m.start() - len(label))
                                + plain[m.end() :]
                            )
                            spans.append((m.start(), m.start() + len(label)))
                    for s in match(index, doc_id, plain, cap, lang, neighbours, points):
                        if s['target_id'] != target:
                            continue
                        is_link = any(a <= s['start'] < b for a, b in spans)
                        mentions.append((field_rank, field, s, is_link, plain))
                if len(mentions) < 2 or not any(m[3] for m in mentions):
                    continue
                first_link = next(i for i, m in enumerate(mentions) if m[3])
                stats['targets'] += 1
                stats[f'first_link_rank:{min(first_link, 3)}'] += 1
                for i, (field_rank, field, s, is_link, plain) in enumerate(mentions):
                    w.writerow(
                        [
                            doc_id,
                            doc_type,
                            lang,
                            target,
                            i,
                            len(mentions),
                            is_link,
                            field,
                            field_rank,
                            s['start'],
                            context(plain, s['start']),
                            in_parentheses(plain, s['start']),
                            s['variant'],
                            s['capitalized'],
                            len(s['key'].split()),
                            s['matched'],
                            excerpt(plain, s['start'], s['end']),
                        ]
                    )
    for k, v in sorted(stats.items()):
        print(f'{k}: {v}')


if __name__ == '__main__':
    main()
