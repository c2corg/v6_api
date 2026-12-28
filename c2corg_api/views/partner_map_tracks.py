"""The tracks of the partner outings, for the outings overlay of the map."""
# Opt-in extra of `GET /outings/map/tracks?partners=1` (views/document_map.py):
# the GPX tracks of the partner outings (skitour.fr, gulliver.it...) that cross
# the box, in the same entries as the tracks of the outings of c2c.
#
# Only the filters that mean the same for a partner outing are applied: `act`,
# `date` and `a`. Any other filter (a route, a user, a text...) is ignored: all
# the partner tracks of the box are returned, there is nothing to match them
# against. A filter that cannot be read means no partner track (never an
# error: the same filters are checked for the outings of c2c).

import datetime

from sqlalchemy import text

from c2corg_api.models import DBSession
from c2corg_api.views.partner_common import (
    InvalidParam,
    array_literal,
    parse_act,
    parse_day,
)
from c2corg_api.views.partner_outings import _a

_TRUE = ('1', 'true')
# the largest id of a PostgreSQL integer: the areas are `integer[]`
MAX_INTEGER = 2**31 - 1


def wants_partners(request):
    """Tell whether the request asks for the partner tracks (`partners=1`)."""
    return request.GET.get('partners', '').strip().lower() in _TRUE


def _date_range(value):
    """Return the `(start, end)` of `date`, either one None if open.

    As the outings listing reads it: `2016-01-01`, `2016-01-01,2016-01-03`,
    `2016-01-01,` (from) and `,2016-01-03` (up to).
    """
    parts = [part.strip() for part in value.split(',')]
    if len(parts) > 2 or not any(parts):
        raise InvalidParam('date')
    start = parse_day(parts[0]) if parts[0] else None
    end = parse_day(parts[-1]) if parts[-1] else None
    if len(parts) == 1:
        end = start
    if start and end and end < start:
        raise InvalidParam('date')
    return start, end


def _conditions(params):
    """Return the `(conditions, binds)` of the filters shared with c2c, or None.

    None: a filter cannot be read.
    """
    conditions, binds = [], {}
    try:
        if params.get('act'):
            binds['act'] = array_literal(parse_act(params['act']))
            conditions.append('p.activities && CAST(:act AS guidebook.activity_type[])')
        if params.get('a'):
            ids = _a(params['a'])
            if any(area_id > MAX_INTEGER for area_id in ids):
                raise InvalidParam('a')
            binds['a'] = array_literal(ids)
            conditions.append('p.area_ids && CAST(:a AS integer[])')
        if params.get('date'):
            start, end = _date_range(params['date'])
            if start:
                binds['start'] = start
                conditions.append('p.date >= :start')
            if end:
                binds['end'] = end
                conditions.append('p.date <= :end')
    except InvalidParam:
        return None
    return conditions, binds


def get_partner_tracks(params, bbox_3857, tolerance, decimals, limit):
    """Return up to `limit` partner tracks crossing the bbox, as map entries.

    `params` are the search filters of the request (see the top of the file),
    `tolerance` and `decimals` the simplification of the tracks of c2c. Only the
    track the outing still links to counts (a replaced link leaves an old
    track). The most recent outings come first.
    """
    if limit < 1:
        return []
    parsed = _conditions(params)
    if parsed is None:
        return []
    conditions, binds = parsed
    xmin, ymin, xmax, ymax = bbox_3857
    binds.update(
        xmin=xmin,
        ymin=ymin,
        xmax=xmax,
        ymax=ymax,
        tolerance=tolerance,
        decimals=decimals,
        limit=limit,
    )
    # `&&` first (the box of the track, the index), then the exact test
    where = ''.join(f' AND {condition}' for condition in conditions)
    rows = (
        DBSession.execute(
            text(
                f"""
                SELECT p.source, p.external_id, p.url, p.title, p.date, p.author,
                       p.activities::text[] AS activities,
                       ST_AsGeoJSON(
                           COALESCE(
                               ST_Simplify(ST_Force2D(t.geom), :tolerance),
                               ST_Force2D(t.geom)),
                           :decimals, 0) AS geojson
                FROM guidebook.partner_tracks t
                JOIN guidebook.partner_outings p
                    ON p.source = t.source AND p.external_id = t.external_id
                WHERE t.geom IS NOT NULL
                  AND p.gpx_url IS NOT NULL AND t.gpx_url = p.gpx_url
                  AND t.geom && ST_MakeEnvelope(:xmin, :ymin, :xmax, :ymax, 3857)
                  AND ST_Intersects(
                      t.geom, ST_MakeEnvelope(:xmin, :ymin, :xmax, :ymax, 3857))
                  {where}
                ORDER BY p.date DESC, p.source, p.id
                LIMIT :limit"""  # nosec B608 (constant SQL, values bound)
            ),
            binds,
        )
        .mappings()
        .all()
    )
    return [_entry(row) for row in rows]


def _entry(row):
    """Return the entry of a track: that of a c2c outing, with `id` and `source`."""
    day = row['date']
    day = day.isoformat() if isinstance(day, datetime.date) else day
    entry = {
        'id': f'{row["source"]}:{row["external_id"]}',
        'source': row['source'],
        'type': 'o',
        'title': row['title'],
        'url': row['url'],
        'activities': list(row['activities']),
        'date_start': day,
        'date_end': day,
        'geometry': {'geom_detail': row['geojson']},
    }
    # the credit of the track is the author on the site (`source`)
    if row['author']:
        entry['author'] = row['author']
    return entry
