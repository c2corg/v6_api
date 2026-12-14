"""Measure one call of a match endpoint that keeps no index in memory.

Each call reads the waypoints and routes within 30 km of the document, and those
associated, builds their index and matches one locale. The capitalization rates are
those written by probe.py (cap_rates.csv).

    python scripts/link-suggestions/bench_call.py --dsn ... --cap-rates /tmp/ls/cap_rates.csv
"""

import argparse
import collections
import csv
import importlib.util
import pathlib
import random
import time

import psycopg

spec = importlib.util.spec_from_file_location(
    'probe', pathlib.Path(__file__).with_name('probe.py')
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

ASSOC = """
with recursive n(id, hop) as (select %(id)s::int, 0
  union select case when a.parent_document_id = n.id then a.child_document_id else a.parent_document_id end, n.hop + 1
  from n join guidebook.associations a on n.id in (a.parent_document_id, a.child_document_id) where n.hop < 2)
select n.id, min(n.hop), d.type from n join guidebook.documents d on d.document_id = n.id
where d.type in ('w','r','c','b','a') group by n.id, d.type"""
POINTS = """select document_id, ST_X(ST_Centroid(coalesce(geom, geom_detail))), ST_Y(ST_Centroid(coalesce(geom, geom_detail)))
from guidebook.documents_geometries where document_id = any(%(ids)s) and coalesce(geom, geom_detail) is not null"""
TARGETS = """
with ids as (
  select g.document_id from guidebook.documents_geometries g
  join unnest(%(xs)s::float8[], %(ys)s::float8[]) p(x, y)
    on ST_DWithin(g.geom, ST_SetSRID(ST_MakePoint(p.x, p.y), 3857), %(r)s)
  union select unnest(%(assoc)s::int[]))
select d.document_id, d.type, l.lang, l.title, rl.title_prefix, w.waypoint_type,
       ST_X(coalesce(g.geom, ST_Centroid(g.geom_detail))), ST_Y(coalesce(g.geom, ST_Centroid(g.geom_detail)))
from ids join guidebook.documents d on d.document_id = ids.document_id
join guidebook.documents_geometries g on g.document_id = d.document_id
join guidebook.documents_locales l on l.document_id = d.document_id
left join guidebook.routes_locales rl on rl.id = l.id
left join guidebook.waypoints w on w.document_id = d.document_id
where d.type in ('w', 'r') and d.redirects_to is null"""


class Small(probe.Data):
    def __init__(self, cur, doc_id):
        self.titles = collections.defaultdict(dict)
        self.doc_type = {}
        self.waypoint_type = {}
        self.route_prefix = {}
        cur.execute(ASSOC, {'id': doc_id})
        hops = {i: h for i, h, _ in cur.fetchall()}
        cur.execute(
            'select document_id, type from guidebook.documents where document_id = any(%(ids)s)',
            {'ids': list(hops)},
        )
        self.all_types = dict(cur.fetchall())
        self.assoc = collections.defaultdict(set)
        cur.execute(
            'select parent_document_id, child_document_id from guidebook.associations where parent_document_id = any(%(ids)s) and child_document_id = any(%(ids)s)',
            {'ids': list(hops)},
        )
        for p, c in cur:
            self.assoc[p].add(c)
            self.assoc[c].add(p)
        cur.execute(POINTS, {'ids': list(hops)})
        self.point = {i: (x, y) for i, x, y in cur}
        refs = self.references(doc_id, {i: h for i, h in hops.items() if i != doc_id})
        xs = [p[0] for p in refs]
        ys = [p[1] for p in refs]
        global SQL_T
        _t = time.perf_counter()
        cur.execute(
            TARGETS,
            {
                'assoc': [i for i in hops if i != doc_id],
                'xs': xs,
                'ys': ys,
                'r': 30000 * 1.45,  # 30 km in Mercator metres around 46°N
            },
        )
        rows = cur.fetchall()
        SQL_T.append(time.perf_counter() - _t)
        for i, t, lang, title, prefix, wt, x, y in rows:
            self.titles[i][lang] = title
            self.doc_type[i] = t
            self.point[i] = (x, y)
            if wt:
                self.waypoint_type[i] = wt
            if prefix:
                self.route_prefix.setdefault(i, {})[lang] = prefix
        try:
            self.build_index()
        except ValueError:
            self.doc_type = {}


SQL_T = []
parser = argparse.ArgumentParser(
    description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
)
parser.add_argument('--dsn', default='postgresql://postgres:test@localhost:5432/c2corg')
parser.add_argument('--cap-rates', required=True)
parser.add_argument('--calls', type=int, default=100)
args = parser.parse_args()
cap = {r['key']: float(r['cap_rate']) for r in csv.DictReader(open(args.cap_rates))}
random.seed(2)
with psycopg.connect(args.dsn) as conn:
    cur = conn.cursor()
    cur.execute(
        "select document_id from guidebook.documents where type in ('r','w','c','b','a') and redirects_to is null"
    )
    ids = random.sample([r[0] for r in cur], args.calls)
    load = []
    build = []
    matching = []
    ntargets = []
    total = []
    for doc_id in ids:
        locs = list(probe.load_locales(conn, [doc_id]))
        if not locs:
            continue
        t0 = time.perf_counter()
        d = Small(cur, doc_id)
        t1 = time.perf_counter()
        if not d.doc_type:
            continue
        for _, _, lang, fields in locs[:1]:
            nb = d.neighbours(doc_id)
            pts = d.references(doc_id, nb)
            linked = (
                set().union(*(probe.linked_targets(x) for x in fields.values()))
                if fields
                else set()
            )
            for x in fields.values():
                list(probe.match(d, doc_id, x, linked, 10, nb, pts, cap, 0.5, lang))
        t2 = time.perf_counter()
        total.append(t2 - t0)
        ntargets.append(len(d.doc_type))
        build.append(t1 - t0)
        matching.append(t2 - t1)

    def q(v):
        v = sorted(v)
        return f'median {1000 * v[len(v) // 2]:.0f} ms, p90 {1000 * v[int(len(v) * 0.9)]:.0f} ms, max {1000 * v[-1]:.0f} ms'

    print(len(total), 'calls')
    print(
        'targets read:',
        f'median {sorted(ntargets)[len(ntargets) // 2]}, max {max(ntargets)}',
    )
    print('targets SQL:', q(SQL_T))
    print('read + index:', q(build))
    print('match:', q(matching))
    print('total:', q(total))
