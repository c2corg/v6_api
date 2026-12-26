import datetime

import pytest
import shapely

from c2corg_api.scripts.routes import benchmark_suggestions as bench
from c2corg_api.tests.views.test_route_suggestion import (
    SUMMIT,
    TRACK,
    add_outing,
    add_route,
    add_waypoint,
    line,
)

# TRACK, 300 m to the east: another recording of the same route
BESIDE = [(lon + 0.004, lat) for lon, lat in TRACK]
ALWAYS = (datetime.date.min, datetime.date.max)


@pytest.mark.parametrize(
    'elevations, expected',
    [
        ([1000, 1500, 1200, 1600], 900),
        # less than 10 m is noise
        ([1000, 1009, 1000, 1009], 0),
        ([1000, 1500, 1495, 1600], 600),
        ([1500, 1000], 0),
    ],
)
def test_climb(elevations, expected):
    assert bench.climb(elevations) == expected


def test_track_params():
    points, highest, climb = bench.track_params(
        shapely.from_wkt(
            'MULTILINESTRING Z ((0 0 1000, 0 5000 1500), (0 5000 1200, 5000 5000 1300))'
        )
    )
    # the lines joined, but not the drop between them
    assert (len(points), highest, climb) == (3, 1500, 600)
    flat = shapely.from_wkt('LINESTRING (0 0, 0 5000)')
    assert bench.track_params(flat)[1:] == (None, None)


def test_first_rank():
    assert bench.first_rank([7, 8, 9], [9, 8]) == 2
    assert bench.first_rank([7], [9]) is None


def test_benchmark(session):
    summit = add_waypoint(session, 'summit', SUMMIT)
    followed = add_route(
        session, 'skitouring', summit, [summit], geom_detail=line(TRACK)
    )
    other = add_route(session, 'skitouring', summit, [summit])
    add_outing(session, followed, geom_detail=line(BESIDE))
    add_outing(session, other, geom_detail=line(BESIDE))
    # left out: the track of its route, and no track
    add_outing(session, followed, geom_detail=line(TRACK))
    add_outing(session, followed)
    session.flush()

    ids = bench.outing_ids(session, *ALWAYS)
    assert len(ids) == 3
    assert bench.outing_ids(session, datetime.date(2026, 1, 2), ALWAYS[1]) == []
    assert len(bench.outing_ids(session, *ALWAYS, sample=2)) == 2

    report = bench.benchmark(session, ids)
    assert report.same_track == 1
    assert sorted(report.ranks['all']) == [1, 2]
    assert len(report.ranks['a route has a track']) == 1
    assert '| all | 2 | 50.0 % | 100.0 % | 100.0 % | 100.0 % |' in report.summary()


def test_weight_argument():
    args = bench.parse_args(['', 'x.ini', '--weight', 'popularity=0.5'])
    assert args.weight == [('popularity', 0.5)]
    with pytest.raises(SystemExit):
        bench.parse_args(['', 'x.ini', '--weight', 'nothing=1'])
