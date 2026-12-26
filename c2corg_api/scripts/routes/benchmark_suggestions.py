"""Measure how well the routes of the outings are suggested from their track.

For each outing with a track, it asks for the routes its track followed, as the
outing editor does (`c2corg_api.views.route_suggestion`), and looks for the
routes its author linked: at which rank is the first of them? Run it before and
after any change of the score. Nothing is written.

    benchmark_route_suggestions development.ini
    benchmark_route_suggestions production.ini --sample 2000 --since 2025-01-01
    benchmark_route_suggestions development.ini --weight popularity=0.5

What would flatter the score is left out: the outing itself in the popularity
of its routes, and the outings whose track is the one of a route they link
(copied from one to the other). The outings saved since the editor suggests
routes (November 2026) are biased towards what it suggested: `--until` leaves
them out.
"""

import argparse
import datetime
import logging
import random
import sys
import time

import numpy
import shapely
from pyproj import Transformer
from sqlalchemy import engine_from_config, text

from c2corg_api.config import get_appsettings, setup_logging
from c2corg_api.models import DBSession
from c2corg_api.views.route_suggestion import (
    LIMIT_MAX,
    WEIGHTS,
    suggested_route_ids,
)

RANKS = (1, 3, 5, 10)
# the editor simplifies the track to this tolerance (EPSG:3857 units)
EDITOR_SIMPLIFY = 20
# smaller ups and downs are noise, in metres (ELEVATION_THRESHOLD of the UI)
CLIMB_THRESHOLD = 10
# two tracks that stay this close are the same one, in EPSG:3857 units
SAME_TRACK = 30

TO_4326 = Transformer.from_crs('EPSG:3857', 'EPSG:4326', always_xy=True)

IDS_QUERY = text(
    """
select o.document_id
from guidebook.outings o
join guidebook.documents d on d.document_id = o.document_id
join guidebook.documents_geometries g on g.document_id = o.document_id
where d.redirects_to is null and st_dimension(g.geom_detail) = 1
  and o.date_end between :since and :until
  and exists (
    select 1 from guidebook.associations a
    where a.child_document_id = o.document_id and a.parent_document_type = 'r')
order by o.document_id
"""
)

OUTING_QUERY = text(
    """
select cast(o.activities as varchar[]) activities,
  st_asewkb(g.geom_detail) track, array_agg(r.document_id) routes,
  bool_or(coalesce(st_dimension(r.geom_detail) = 1, false)) route_track,
  coalesce(min(st_hausdorffdistance(
    st_force2d(g.geom_detail), st_force2d(r.geom_detail))) < :same_track, false)
    same_track
from guidebook.outings o
join guidebook.documents_geometries g on g.document_id = o.document_id
join guidebook.associations a
  on a.child_document_id = o.document_id and a.parent_document_type = 'r'
join guidebook.documents d
  on d.document_id = a.parent_document_id and d.redirects_to is null
join guidebook.documents_geometries r on r.document_id = d.document_id
where o.document_id = :outing_id
group by o.document_id, g.document_id
"""
)


def climb(elevations, threshold=CLIMB_THRESHOLD):
    """Return the elevation gain of a line, as the UI computes it."""
    total = 0
    low, high = elevations[0], None
    for elevation in elevations:
        if high is None:
            low = min(low, elevation)
            if elevation - low >= threshold:
                high = elevation
        elif elevation > high:
            high = elevation
        elif high - elevation >= threshold:
            total += high - low
            low, high = elevation, None
    return total + (high - low if high is not None else 0)


def track_params(track):
    """Return what the editor sends for a track, None if it has no line.

    The points (lon, lat), then the highest point and the climb in metres (None
    without elevations).
    """
    lines = [
        shapely.get_coordinates(line, include_z=True)
        for line in shapely.get_parts(track)
        if not line.is_empty
    ]
    points = numpy.concatenate([line[:, :2] for line in lines]) if lines else []
    if len(points) < 2:
        return None
    simplified = shapely.simplify(shapely.LineString(points), EDITOR_SIMPLIFY)
    lon, lat = TO_4326.transform(*shapely.get_coordinates(simplified).T)
    lon_lat = [
        (round(float(x), 5), round(float(y), 5)) for x, y in zip(lon, lat, strict=True)
    ]
    # 0 is no elevation, as for the UI
    heights = [z[numpy.isfinite(z) & (z != 0)] for z in (line[:, 2] for line in lines)]
    heights = [z for z in heights if len(z) > 1]
    if not heights:
        return lon_lat, None, None
    highest = max(float(z.max()) for z in heights)
    return lon_lat, round(highest), round(sum(climb(z.tolist()) for z in heights))


def first_rank(suggested, routes):
    """Return the rank of the first of the `routes` suggested, None without any."""
    return next((i for i, rid in enumerate(suggested, 1) if rid in routes), None)


class Report:
    """The ranks found, for all the outings and by kind of outing."""

    def __init__(self):
        self.ranks = {}
        self.times = []
        self.same_track = 0

    def add(self, kinds, rank):
        for kind in ('all', *kinds):
            self.ranks.setdefault(kind, []).append(rank)

    def table(self):
        """Return the share of the outings with a route in the first N (markdown)."""
        lines = [
            '| outings | number | ' + ' | '.join(f'top {n}' for n in RANKS) + ' |',
            '|---' * (len(RANKS) + 2) + '|',
        ]
        for kind, ranks in self.ranks.items():
            cells = [
                f'{100 * sum(1 for r in ranks if r and r <= n) / len(ranks):.1f} %'
                for n in RANKS
            ]
            lines.append(f'| {kind} | {len(ranks)} | ' + ' | '.join(cells) + ' |')
        return '\n'.join(lines)

    def summary(self):
        lines = [
            self.table(),
            '',
            f'left out, same track as a route: {self.same_track}',
        ]
        if self.times:
            p50, p90, highest = numpy.percentile(self.times, [50, 90, 100])
            lines.append(
                f'query time (ms): median {p50:.1f}, p90 {p90:.1f}, max {highest:.1f}'
            )
        return '\n'.join(lines)


def outing_ids(session, since, until, sample=None):
    """Return the ids of the outings to measure: all, or the same random sample."""
    ids = list(session.execute(IDS_QUERY, {'since': since, 'until': until}).scalars())
    if sample and sample < len(ids):
        ids = sorted(random.Random(0).sample(ids, sample))  # nosec B311
    return ids


def benchmark(session, ids, weights=WEIGHTS, elevations=True):
    """Return the `Report` of the suggestions for the tracks of these outings."""
    report = Report()
    for outing_id in ids:
        outing = session.execute(
            OUTING_QUERY, {'outing_id': outing_id, 'same_track': SAME_TRACK}
        ).one_or_none()
        params = outing and track_params(shapely.from_wkb(bytes(outing.track)))
        if not params:
            continue
        if outing.same_track:
            report.same_track += 1
            continue
        points, elevation_max, height_diff_up = params
        start = time.perf_counter()
        suggested = suggested_route_ids(
            points,
            outing.activities,
            LIMIT_MAX,
            elevation_max=elevation_max if elevations else None,
            height_diff_up=height_diff_up if elevations else None,
            without_outing=outing_id,
            weights=weights,
        )
        report.times.append((time.perf_counter() - start) * 1000)
        track = 'a route has a track' if outing.route_track else 'no route has a track'
        report.add([track, *outing.activities], first_rank(suggested, outing.routes))
    return report


def _weight(value):
    name, _, weight = value.partition('=')
    if name not in WEIGHTS:
        raise argparse.ArgumentTypeError(
            f'unknown weight {name!r}: one of {", ".join(WEIGHTS)}'
        )
    try:
        return name, float(weight)
    except ValueError:
        raise argparse.ArgumentTypeError(f'invalid number {weight!r}') from None


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description='Measure how well the routes of the outings are suggested from '
        'their track. Nothing is written.'
    )
    parser.add_argument('config_uri', help='the settings, e.g. development.ini')
    parser.add_argument(
        '--sample', type=int, help='only this many outings, always the same ones'
    )
    parser.add_argument(
        '--since',
        type=datetime.date.fromisoformat,
        default=datetime.date.min,
        help='only the outings from this day (YYYY-MM-DD)',
    )
    parser.add_argument(
        '--until',
        type=datetime.date.fromisoformat,
        default=datetime.date.max,
        help='only the outings until this day (YYYY-MM-DD)',
    )
    parser.add_argument(
        '--weight',
        type=_weight,
        action='append',
        default=[],
        metavar='NAME=VALUE',
        help=f'try another weight of the score: {", ".join(WEIGHTS)}',
    )
    parser.add_argument(
        '--without-elevations',
        action='store_true',
        help='as for the tracks without elevations, or a client that sends none',
    )
    return parser.parse_args(argv[1:])


def main(argv=sys.argv):
    args = parse_args(argv)
    setup_logging(args.config_uri)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARN)
    settings = get_appsettings(args.config_uri)
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    try:
        DBSession.execute(text('SET TRANSACTION READ ONLY'))
        report = benchmark(
            DBSession,
            outing_ids(DBSession, args.since, args.until, args.sample),
            weights=WEIGHTS | dict(args.weight),
            elevations=not args.without_elevations,
        )
    finally:
        DBSession.rollback()
    print(report.summary())
    return 0


if __name__ == '__main__':
    sys.exit(main())
