"""Study the links already written.

The same document linked several times, and which mention gets the link.

1. Duplicate links: per locale, the documents linked more than once (any type
   of document, wikilinks `[[type/id|label]]`), where (same field or not) and
   how far apart.
2. The mention linked: for each waypoint or route linked in a text where its
   name is also written elsewhere as plain text, is the link on the first
   mention, and what tells the linked mention from the others (field, heading,
   list, variant of the name...).

    python scripts/link-suggestions/mentions.py --dsn ... \
        --cap-rates /tmp/ls/cap_rates.csv --out /tmp/mentions

Writes duplicates.csv and mentions.csv (one row per mention of a linked document).
"""

import argparse
import collections
import csv
import importlib.util
import pathlib
import re

import psycopg

spec = importlib.util.spec_from_file_location(
    'probe', pathlib.Path(__file__).with_name('probe.py')
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

_LINE_START_RE = re.compile(r'^\s*(#+|[-*+]|\d+[.)]|L#|R#|\|)', re.MULTILINE)


def line_of(text, pos):
    start = text.rfind('\n', 0, pos) + 1
    end = text.find('\n', pos)
    return text[start : end if end >= 0 else len(text)]


def context(text, pos):
    """Return the kind of line of a position: heading, list, pitch, table or text."""
    # the | of the links are not columns
    line = re.sub(r'\[\[[^\]]*\]\]', 'x', line_of(text, pos)).lstrip()
    if line.startswith('#'):
        return 'heading'
    if line.startswith(('L#', 'R#')):
        return 'pitch'
    if line.startswith('|') or line.count('|') >= 2:
        return 'table'
    if re.match(r'([-*+]|\d+[.)])\s', line):
        return 'list'
    return 'text'


def in_parentheses(text, pos):
    before = text[:pos]
    return before.rfind('(') > before.rfind(')')


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--dsn', default='postgresql://postgres:test@localhost:5432/c2corg'
    )
    parser.add_argument('--cap-rates', required=True)
    parser.add_argument('--out', default='/tmp/mentions')  # nosec B108: a study script
    args = parser.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cap = {r['key']: float(r['cap_rate']) for r in csv.DictReader(open(args.cap_rates))}

    with psycopg.connect(args.dsn) as conn:
        data = probe.Data(conn)
        locales = list(probe.load_locales(conn, types=probe.CAP_RATE_TYPES))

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
                for m in probe._WIKILINK_RE.finditer(text):
                    letter = probe.LINK_TYPE_LETTERS.get(m.group('type'), '?')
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
                        len({probe.name_key(lb) for _, _, lb, _ in found}) == 1,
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
            if doc_type not in probe.SOURCE_TYPES:
                continue
            targets = set()
            for text in fields.values():
                for m in probe._WIKILINK_RE.finditer(text):
                    if probe.LINK_TYPE_LETTERS.get(m.group('type')) in ('w', 'r'):
                        targets.add(int(m.group('id')))
            targets &= set(data.doc_type)
            if not targets:
                continue
            neighbours = data.neighbours(doc_id)
            points = data.references(doc_id, neighbours)
            for target in targets:
                mentions = []
                for field_rank, (field, text) in enumerate(fields.items()):
                    spans = []
                    plain = text
                    for m in reversed(list(probe._WIKILINK_RE.finditer(text))):
                        if (
                            probe.LINK_TYPE_LETTERS.get(m.group('type')) in ('w', 'r')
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
                    linked = probe.linked_targets(plain) - {target}
                    for s in probe.match(
                        data,
                        doc_id,
                        plain,
                        linked,
                        10,
                        neighbours,
                        points,
                        cap,
                        0.5,
                        lang,
                    ):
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
                            s['key_words'],
                            s['matched'],
                            probe.excerpt(plain, s['start'], s['end']),
                        ]
                    )
    for k, v in sorted(stats.items()):
        print(f'{k}: {v}')


if __name__ == '__main__':
    main()
