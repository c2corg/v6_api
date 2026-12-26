"""The routes an outing's GPS track most likely followed, best first."""
# Used by the outing editor once a track is added: it lists these routes to
# associate. The weights were fitted on the 565 outings of the dev database
# (July 2026) that have a track, then rounded: a route of the outing is in the
# first 5 for 9 outings out of 10, the first one for 6 out of 10. Measure any
# change of the score with scripts/routes/benchmark_suggestions.py.
#
# Elasticsearch only has the point of a route, so this runs in PostGIS, which
# has the route tracks and the waypoints.
#
# The route tracks are sampled with ST_LineInterpolatePoint and
# generate_series (the start of the track included). Measuring the route track
# inside a buffer of the outing track ranked as well but took 1 to 2 s (p90):
# with the samples, the whole query takes 10 ms (median), 18 ms (p90).
#
# JIT is off for this query (#2635). Its estimated cost is close to
# jit_above_cost (100,000: 92,000 to 97,000 on the 2018 dump, more on prod),
# and compiling it costs far more than running it: 4 ms without JIT, 22 ms with
# JIT, 250 ms with JIT inlining and optimization (cost over 500,000).

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import String

from c2corg_api.models import DBSession
from c2corg_api.views.document_listings import get_documents_for_ids
from c2corg_api.views.document_schemas import route_documents_config

# the track is simplified to this tolerance first, in metres
SIMPLIFY = 20
# the candidates: the routes whose point is this close to the track, in metres
CANDIDATE_DISTANCE = 2000
# and only the nearest ones: a track has ~50 candidates (99% of the outing
# tracks are under 63 km). This bounds the cost of a public GET: a 150 km
# zigzag of 5000 points had 2500 candidates and took 2 s.
MAX_CANDIDATES = 300
# a waypoint or a point of a route track this close is on the track, in metres
NEAR = 300
# the same for the overlap of the two tracks: tighter, to tell apart the
# routes of a same valley or summit
CLOSE = 100
# the points taken along a route track: SAMPLES + 1
SAMPLES = 20
# the points taken along the GPS track: TRACK_SAMPLES + 1
TRACK_SAMPLES = 40
# the weights of the score. Most of the signals are between 0 and 1
WEIGHTS = {
    # the part of the route track near the GPS track, and close to it
    'route_near': 0.2,
    'route_close': 1.3,
    # the part of the GPS track close to the route track
    'track_close': 2.1,
    # the route has a track. Negative: the overlaps above only exist for such
    # a route, so one the GPS track did not follow ranks below a route without
    # a track, of which nothing is known
    'has_track': -1.7,
    # the main waypoint is near the GPS track, the part of the waypoints that are
    'main_waypoint': 1.5,
    'waypoints': 2.0,
    # the route point is near the GPS track (see DISTANCE_SCALE)
    'distance': 1.8,
    # the highest point and the climb of the route are those of the GPS track
    'elevation_max': 2.0,
    'height_diff_up': 1.0,
    # the outings of the route, on a log scale: it only sorts routes that the
    # rest cannot tell apart. Not fitted: the dev database has few of the
    # outings, and the weight it gives (0.7) lets the popular routes win on the
    # counts of production
    'popularity': 0.3,
}
# the closeness of two values is exp(-difference / scale): these scales, in
# metres, for the distance, the highest points and the climbs
DISTANCE_SCALE = 500
ELEVATION_MAX_SCALE = 80
HEIGHT_DIFF_UP_SCALE = 200
# the closeness when one of the two values is missing: neither a match, nor as
# bad as a mismatch
UNKNOWN_CLOSENESS = 0.2

LIMIT_DEFAULT = 50
LIMIT_MAX = 100

# Distances are in metres on the ground: EPSG:3857 stretches them by
# 1 / cos(latitude), so the distances in metres are multiplied by `k`.
# The candidates use the index on the route point (ST_DWithin). The overlap is
# only computed for a route track whose box touches the track. The exponents
# stop at -50 (0 for the score): exp() fails on an underflow.
# greatest() ignores the nulls: a missing value is replaced inside.
SUGGESTION_QUERY = text(
    """
with t as (
  select st_simplify(st_transform(line, 3857), :simplify * k) trk, k
  from (
    select line, 1 / cos(radians(st_y(st_centroid(line)))) k
    from (select st_setsrid(st_geomfromtext(:wkt), 4326) line) l
  ) s
),
c as (
  select r.document_id rid, r.main_waypoint_id main_wp, g.geom rgeom,
    g.geom_detail rtrk, r.elevation_max, r.height_diff_up, t.trk, t.k,
    g.geom_detail is not null and st_dimension(g.geom_detail) = 1 has_track
  from t
  join guidebook.documents_geometries g
    on st_dwithin(g.geom, t.trk, :candidate_distance * t.k)
  join guidebook.routes r on r.document_id = g.document_id
  join guidebook.documents d
    on d.document_id = r.document_id and d.redirects_to is null
  where cast(:activities as varchar[]) is null
    or cast(r.activities as varchar[]) && cast(:activities as varchar[])
  order by st_distance(g.geom, t.trk)
  limit :max_candidates
),
s as (
  select c.rid, c.has_track, c.elevation_max, c.height_diff_up,
    st_distance(c.rgeom, c.trk) / c.k distance,
    coalesce(o.near, 0) route_near, coalesce(o.close, 0) route_close,
    coalesce((
      select avg(st_dwithin(
        st_lineinterpolatepoint(c.trk, i::float / :track_samples),
        c.rtrk, :close * c.k)::int)
      from generate_series(0, :track_samples) i
      where c.has_track and c.rtrk && st_expand(c.trk, :close * c.k)
    ), 0) track_close,
    coalesce((
      select st_dwithin(wg.geom, c.trk, :near * c.k)::int
      from guidebook.documents_geometries wg
      where wg.document_id = c.main_wp
    ), 0) main_waypoint,
    coalesce((
      select avg(st_dwithin(wg.geom, c.trk, :near * c.k)::int)
      from guidebook.associations a
      join guidebook.documents_geometries wg
        on wg.document_id = a.parent_document_id
      where a.child_document_id = c.rid and a.parent_document_type = 'w'
    ), 0) waypoints,
    (
      select count(*) from guidebook.associations a
      where a.parent_document_id = c.rid and a.child_document_type = 'o'
        and a.child_document_id is distinct from cast(:without_outing as integer)
    ) outings
  from c
  left join lateral (
    select avg((d <= :near * c.k)::int) near, avg((d <= :close * c.k)::int) as close
    from (
      select st_distance(
        st_lineinterpolatepoint(p.geom, i::float / :samples), c.trk) d
      from st_dump(c.rtrk) p, generate_series(0, :samples) i
      where st_length(p.geom) > 0
    ) points
  ) o on c.has_track and c.rtrk && st_expand(c.trk, :near * c.k)
)
select rid from s
order by :w_route_near * route_near + :w_route_close * route_close
  + :w_track_close * track_close + :w_has_track * has_track::int
  + :w_main_waypoint * main_waypoint + :w_waypoints * waypoints
  + :w_distance * exp(greatest(-distance / :distance_scale, -50))
  + :w_elevation_max * exp(greatest(coalesce(
      -abs(elevation_max - cast(:elevation_max as float))
      / :elevation_max_scale, ln(:unknown)), -50))
  + :w_height_diff_up * exp(greatest(coalesce(
      -abs(height_diff_up - cast(:height_diff_up as float))
      / :height_diff_up_scale, ln(:unknown)), -50))
  + :w_popularity * ln(1 + outings) desc, distance, rid
limit :limit
"""
).bindparams(bindparam('activities', type_=ARRAY(String)))


def suggest_routes(request):
    """Return the routes near a GPS track, the most likely first."""
    validated = request.validated
    ids = suggested_route_ids(
        validated['track'],
        validated.get('activities'),
        min(validated.get('limit') or LIMIT_DEFAULT, LIMIT_MAX),
        elevation_max=validated.get('elevation_max'),
        height_diff_up=validated.get('height_diff_up'),
    )
    # the listing keeps the order of the ids
    return get_documents_for_ids(ids, validated.get('lang'), route_documents_config)


def suggested_route_ids(
    points,
    activities,
    limit,
    *,
    elevation_max=None,
    height_diff_up=None,
    without_outing=None,
    weights=WEIGHTS,
):
    """Return the ids of the routes near a track of (lon, lat), best first.

    `elevation_max` and `height_diff_up` are those of the track, in metres, if
    known. The benchmark leaves an outing out of the popularity
    (`without_outing`) and tries other `weights`.
    """
    wkt = 'LINESTRING({})'.format(', '.join(f'{lon!r} {lat!r}' for lon, lat in points))
    # until the end of the request's transaction: see the top of this module
    DBSession.execute(text('SET LOCAL jit = off'))
    rows = DBSession.execute(
        SUGGESTION_QUERY,
        {
            'wkt': wkt,
            'activities': activities or None,
            'limit': limit,
            'simplify': SIMPLIFY,
            'candidate_distance': CANDIDATE_DISTANCE,
            'max_candidates': MAX_CANDIDATES,
            'near': NEAR,
            'samples': SAMPLES,
            'close': CLOSE,
            'track_samples': TRACK_SAMPLES,
            'elevation_max': elevation_max,
            'height_diff_up': height_diff_up,
            'distance_scale': DISTANCE_SCALE,
            'elevation_max_scale': ELEVATION_MAX_SCALE,
            'height_diff_up_scale': HEIGHT_DIFF_UP_SCALE,
            'unknown': UNKNOWN_CLOSENESS,
            'without_outing': without_outing,
            **{f'w_{name}': weight for name, weight in weights.items()},
        },
    )
    return [rid for (rid,) in rows]


def decode_polyline(encoded, precision=5):
    """Return the (lon, lat) points of an encoded polyline."""
    # The encoded polyline format of Google, as ol/format/Polyline writes it:
    # each value is the difference from the previous one, times 10^precision,
    # in chunks of 5 bits (+ 63, as ASCII). It is lat, lon: points are
    # returned as lon, lat. A malformed string raises ValueError.
    values = []
    value = shift = 0
    # 6 chunks hold 30 bits: more than any longitude or latitude needs, and a
    # longer value would only grow an integer from a hostile string
    max_shift = 30
    for char in encoded:
        byte = ord(char) - 63
        if not 0 <= byte < 64:
            raise ValueError(f'invalid character {char!r}')
        if shift >= max_shift:
            raise ValueError('value too long')
        value |= (byte & 0x1F) << shift
        shift += 5
        if byte < 0x20:
            values.append(~(value >> 1) if value & 1 else value >> 1)
            value = shift = 0
    if shift or len(values) % 2:
        raise ValueError('truncated polyline')
    factor = 10**precision
    points = []
    lat = lon = 0
    for i in range(0, len(values), 2):
        lat += values[i]
        lon += values[i + 1]
        points.append((lon / factor, lat / factor))
    return points
