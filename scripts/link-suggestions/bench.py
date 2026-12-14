"""Measure the cost of the link suggestions on a database.

Time and memory of each phase of a full run, then of the incremental cases (edited
documents, a renamed or moved target).

    python scripts/link-suggestions/bench.py --dsn postgresql://postgres:test@localhost:5432/c2cprod

The figures of docs/link-suggestions.md (Measures) come from it, on the production dump.
"""

import argparse
import importlib.util
import pathlib
import random
import resource
import statistics
import time

import psycopg

spec = importlib.util.spec_from_file_location(
    'probe', pathlib.Path(__file__).with_name('probe.py')
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def rss():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def cpu():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


def analyse(data, locales, cap):
    """Match the locales, as a run does; return the time of each."""
    per = []
    for doc_id, _, lang, fields in locales:
        t = time.perf_counter()
        nb = data.neighbours(doc_id)
        pts = data.references(doc_id, nb)
        linked = (
            set().union(*(probe.linked_targets(x) for x in fields.values()))
            if fields
            else set()
        )
        for x in fields.values():
            list(probe.match(data, doc_id, x, linked, 10, nb, pts, cap, 0.5, lang))
        per.append(time.perf_counter() - t)
    return per


AROUND = """
  with p as (select coalesce(geom, ST_Centroid(geom_detail)) p
             from guidebook.documents_geometries where document_id = %(id)s)
  select d.document_id
  from guidebook.documents d left join guidebook.documents_geometries g using (document_id), p
  where d.type in ('r', 'w', 'c', 'b', 'a') and d.redirects_to is null
    and (coalesce(g.geom, g.geom_detail) is null
         or ST_DWithin(coalesce(g.geom, ST_Centroid(g.geom_detail)), p.p,
                       30000 / cos(radians(ST_Y(ST_Transform(p.p, 4326))))))
  union select child_document_id from guidebook.associations where parent_document_id = %(id)s
  union select parent_document_id from guidebook.associations where child_document_id = %(id)s
"""


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--dsn', default='postgresql://postgres:test@localhost:5432/c2corg'
    )
    parser.add_argument('--targets', type=int, default=20, help='renamed targets drawn')
    args = parser.parse_args()
    random.seed(1)
    with psycopg.connect(args.dsn) as conn:
        t, c = time.time(), cpu()
        data = probe.Data(conn)
        print(
            f'index: {time.time() - t:.1f}s, {cpu() - c:.1f}s CPU, {len(data.index)} keys, peak {rss():.0f} MB'
        )
        t, c = time.time(), cpu()
        locales = list(probe.load_locales(conn, types=probe.CAP_RATE_TYPES))
        print(
            f'all texts: {len(locales)} locales, {time.time() - t:.1f}s, {cpu() - c:.1f}s CPU, peak {rss():.0f} MB'
        )
        t, c = time.time(), cpu()
        cap = probe.capitalization_rates(data, locales)
        print(
            f'capitalization rates: {time.time() - t:.1f}s, {cpu() - c:.1f}s CPU, {len(cap)} keys'
        )
        sources = [locale for locale in locales if locale[1] in probe.SOURCE_TYPES]
        del locales
        t, c = time.time(), cpu()
        per = sorted(analyse(data, sources, cap))
        print(
            f'matching {len(sources)} locales: {time.time() - t:.1f}s, {cpu() - c:.1f}s CPU, peak {rss():.0f} MB'
        )
        print(
            f'  a locale: mean {1000 * statistics.mean(per):.1f} ms, median {1000 * per[len(per) // 2]:.1f} ms, '
            f'p99 {1000 * per[int(len(per) * 0.99)]:.0f} ms, max {1000 * per[-1]:.0f} ms'
        )
        ids = sorted({locale[0] for locale in sources})
        del sources
        for n in (200, 1000):
            t, c = time.time(), cpu()
            locales = list(probe.load_locales(conn, random.sample(ids, n)))
            analyse(data, locales, cap)
            print(
                f'{n} edited documents ({len(locales)} locales): {time.time() - t:.1f}s, {cpu() - c:.1f}s CPU'
            )
        cur = conn.cursor()
        targets = random.sample(sorted(data.doc_type), args.targets)
        keys_of = {}
        for key, docs in data.index.items():
            for doc in docs:
                keys_of.setdefault(doc, set()).add(key)
        n_all = n_hit = cpu_all = cpu_hit = 0
        for target in targets:
            cur.execute(AROUND, {'id': target})
            locales = list(probe.load_locales(conn, [r[0] for r in cur]))
            c = cpu()
            analyse(data, locales, cap)
            cpu_all += cpu() - c
            n_all += len(locales)
            c = cpu()
            keys = keys_of.get(target, set())
            hit = []
            for locale in locales:
                words = probe.tokens(' '.join(locale[3].values()))
                folded = ' ' + ' '.join(w for w, _, _ in words) + ' '
                if any(f' {k} ' in folded for k in keys):
                    hit.append(locale)
            analyse(data, hit, cap)
            cpu_hit += cpu() - c
            n_hit += len(hit)
        n = len(targets)
        print(
            f'renamed target, all the texts around: {n_all / n:.0f} locales, {cpu_all / n:.1f}s CPU'
        )
        print(
            f'renamed target, the texts with its names: {n_hit / n:.0f} locales, {cpu_hit / n:.2f}s CPU (scan included)'
        )


if __name__ == '__main__':
    main()
