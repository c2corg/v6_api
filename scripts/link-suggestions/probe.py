"""Measure the suggestions of internal links on a database: what the job would suggest.

Calls the package c2corg_api.linksuggest (the rules of the site), without writing to
the database. To measure the precision and recall again after a change of the rules,
on a dump of the site. In the app container (the package and its dependencies):

    python scripts/link-suggestions/probe.py \
        --dsn postgresql://postgres:test@postgresql:5432/c2corg --out /tmp/ls

It writes:

- `suggestions.csv`: one row per suggestion (a link to add, remove or retarget), with
  its rule and level, and the text around;
- `recall.csv`: the links already written to waypoints and routes, each turned back
  into plain text: found again (right target), found with another target, or missed;
- `cap_rates.csv`: how often each name is written capitalized (all the texts, the
  outings included): given back with --cap-rates, the next runs skip counting them
  (11 minutes on production);
- a summary on stdout: the suggestions by rule and level, the recall.
"""

import argparse
import collections
import csv
import pathlib
import sys
import time

from sqlalchemy import create_engine

from c2corg_api.linksuggest import load
from c2corg_api.linksuggest.analyse import analyse_locale
from c2corg_api.linksuggest.index import target_keys
from c2corg_api.linksuggest.matching import (
    cap_rate,
    count_capitalized,
    match,
    new_counts,
)
from c2corg_api.linksuggest.names import (
    LINK_TYPE_LETTERS,
    TEXT_FIELDS,
    WIKILINK_RE,
    name_key,
)

FIELD_ORDER = [f for fields in TEXT_FIELDS.values() for f in fields]
EXCERPT_CHARS = 60


def excerpt(text, start, end, chars=EXCERPT_CHARS):
    before = max(0, start - chars)
    return text[before : end + chars].replace('\n', ' ')


def title_of(index, target_id):
    target = index.targets.get(target_id)
    if target is None:
        return ''
    title = target.titles.get('fr') or next(iter(target.titles.values()), '')
    prefix = target.prefixes.get('fr') or next(iter(target.prefixes.values()), '')
    return f'{prefix} : {title}' if prefix else title


def read_cap_counts(path):
    """Read cap_rates.csv: {key: (capitalized, total)}."""
    with open(path, newline='') as f:
        return {
            r['key']: (int(r['capitalized']), int(r['total']))
            for r in csv.DictReader(f)
        }


def count_cap_rates(conn, index):
    """Count how each name is written in all the texts: {key: (capitalized, total)}."""
    counts = new_counts()
    for fields in load.read_all_texts(conn):
        for text in fields.values():
            count_capitalized(index, text, counts)
    return {key: (c, n) for key, (c, n) in counts.items() if n}


def recall_of(index, doc_id, lang, fields, cap_rates):
    """Yield, for each link to a waypoint or route, what the matching finds there.

    The link is turned back into plain text (its label), the other links kept:
    (field, target, label, label is a name of the target, outcome, found target, rule).
    """
    neighbours = index.neighbours(doc_id)
    points = index.references(doc_id, neighbours)
    for field, text in fields.items():
        for m in WIKILINK_RE.finditer(text):
            target = int(m.group('id'))
            if (
                LINK_TYPE_LETTERS.get(m.group('type')) not in ('w', 'r')
                or target not in index.targets
            ):
                continue
            label = m.group('label') or ''
            plain = (
                text[: m.start()]
                + label
                + ' ' * (m.end() - m.start() - len(label))
                + text[m.end() :]
            )
            found = [
                s
                for s in match(
                    index, doc_id, plain, cap_rates, lang, neighbours, points
                )
                if m.start() <= s['start'] < m.start() + len(label)
            ]
            if any(s['target_id'] == target for s in found):
                outcome = 'found'
            elif found:
                outcome = 'wrong_target'
            else:
                outcome = 'missed'
            is_name = name_key(label) in target_keys(index.targets[target])
            first = found[0] if found else {}
            yield (
                field,
                target,
                label,
                is_name,
                outcome,
                first.get('target_id', ''),
                f'{first["mode"]}_{first["variant"]}' if first else '',
            )


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--dsn', default='postgresql://postgres:test@postgresql:5432/c2corg'
    )
    parser.add_argument('--out', required=True)
    parser.add_argument(
        '--cap-rates', help='cap_rates.csv of a previous run: not counted again'
    )
    args = parser.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    dsn = args.dsn.replace('postgresql://', 'postgresql+psycopg2://', 1)

    with create_engine(dsn).connect() as conn:
        t0 = time.time()
        index = load.load_index(conn)
        print(
            f'index of {len(index)} targets in {time.time() - t0:.1f}s', file=sys.stderr
        )
        t0 = time.time()
        if args.cap_rates:
            counts = read_cap_counts(args.cap_rates)
        else:
            counts = count_cap_rates(conn, index)
            with open(out / 'cap_rates.csv', 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['key', 'capitalized', 'total'])
                w.writerows((k, c, n) for k, (c, n) in sorted(counts.items()))
        cap_rates = {key: cap_rate(c, n) for key, (c, n) in counts.items()}
        print(
            f'{len(cap_rates)} capitalization rates in {time.time() - t0:.1f}s',
            file=sys.stderr,
        )

        t0 = time.time()
        n_locales = n_chars = 0
        stats = collections.Counter()
        recall = collections.Counter()
        with (
            open(out / 'suggestions.csv', 'w', newline='') as f,
            open(out / 'recall.csv', 'w', newline='') as r,
        ):
            w = csv.writer(f)
            w.writerow(
                [
                    'source_id',
                    'source_type',
                    'lang',
                    'field',
                    'action',
                    'rule',
                    'level',
                    'associated',
                    'distance_km',
                    'capitalized',
                    'matched',
                    'key',
                    'target_id',
                    'target_type',
                    'waypoint_type',
                    'target_title',
                    'current_target_id',
                    'linked',
                    'main',
                    'excerpt',
                ]
            )
            rw = csv.writer(r)
            rw.writerow(
                [
                    'source_id',
                    'source_type',
                    'lang',
                    'field',
                    'link_target',
                    'label',
                    'label_is_name',
                    'outcome',
                    'found_target',
                    'found_title',
                    'rule',
                ]
            )
            for doc_id, doc_type, lang, _, fields in load.read_locales(conn):
                fields = {k: fields[k] for k in FIELD_ORDER if k in fields}
                n_locales += 1
                n_chars += sum(len(t) for t in fields.values())
                for s in analyse_locale(
                    index, cap_rates, doc_id, lang, fields, doc_type=doc_type
                ):
                    stats[(s.action, s.rule, s.level)] += 1
                    target = index.targets.get(s.target_id)
                    w.writerow(
                        [
                            doc_id,
                            doc_type,
                            lang,
                            s.field,
                            s.action,
                            s.rule,
                            s.level,
                            s.associated,
                            s.distance_km,
                            s.capitalized,
                            s.matched,
                            s.key,
                            s.target_id,
                            index.types.get(s.target_id, ''),
                            (target.waypoint_type or '') if target else '',
                            title_of(index, s.target_id),
                            s.current_target_id or '',
                            s.linked,
                            s.main,
                            excerpt(fields[s.field], s.start, s.end),
                        ]
                    )
                for field, target, label, is_name, outcome, found, rule in recall_of(
                    index, doc_id, lang, fields, cap_rates
                ):
                    recall[(is_name, outcome)] += 1
                    rw.writerow(
                        [
                            doc_id,
                            doc_type,
                            lang,
                            field,
                            target,
                            label,
                            is_name,
                            outcome,
                            found,
                            title_of(index, found) if found else '',
                            rule,
                        ]
                    )

    print(
        f'{n_locales} locales, {n_chars / 1e6:.1f} M characters in '
        f'{time.time() - t0:.1f}s'
    )
    print(f'{sum(stats.values())} suggestions:')
    for (action, rule, level), n in sorted(stats.items()):
        print(f'  {action:9} {rule:22} {level:6} {n}')
    for is_name in (True, False):
        total = sum(v for (n, _), v in recall.items() if n == is_name)
        print(
            f'recall on {total} links to waypoints and routes, the label '
            f'{"is" if is_name else "is not"} a name of the target:'
        )
        for (n, outcome), v in recall.most_common():
            if n == is_name:
                print(f'  {outcome}: {v} ({100 * v / max(total, 1):.0f}%)')


if __name__ == '__main__':
    main()
