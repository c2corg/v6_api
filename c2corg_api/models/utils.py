import re

import sqlalchemy as sa
from geoalchemy2 import WKBElement
from geoalchemy2 import shape as ga_shape
from geomet import wkb
from shapely.geometry import GeometryCollection, LineString, MultiLineString, shape
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.expression import and_
from sqlalchemy.sql.functions import func

from c2corg_api.ext.wkb import is_empty_wkb


def copy_attributes(obj_from, obj_to, attributes):
    """Copy the given attributes from `obj_from` to `obj_to` (shallow copy)."""
    for attribute in attributes:
        if hasattr(obj_from, attribute):
            current_val = getattr(obj_to, attribute)
            new_val = getattr(obj_from, attribute)

            # To make the SQLAlchemy check if a document has changed work
            # properly, we only copy an attribute if the value has changed.
            # For geometries, we always copy the value.
            if (
                isinstance(current_val, WKBElement)
                or isinstance(new_val, WKBElement)
                or current_val != new_val
            ):
                setattr(obj_to, attribute, new_val)


class ArrayOfEnum(postgresql.ARRAY):
    """SQLAlchemy type for an array of enums.

    SQLAlchemy type for an array of enums.
    http://docs.sqlalchemy.org/en/latest/dialects/postgresql.html#postgresql-array-of-enum.
    """

    def bind_expression(self, bindvalue):
        return sa.cast(bindvalue, self)

    def result_processor(self, dialect, coltype):
        super_rp = super().result_processor(dialect, coltype)

        def handle_raw_string(value):
            if value == '{}':
                return []
            else:
                inner = re.match(r'^{(.*)}$', value).group(1)
                return inner.split(',')

        def process(value):
            if value is None:
                return None
            return super_rp(handle_raw_string(value))

        return process


def extend_dict(d1, d2):
    """Update `d1` with the entries of `d2` and return `d1`."""
    d1.update(d2)
    return d1


def get_mid_point(wkb_track):
    """Get the point in the middle of a track.

    If the track is a MultiLineString the point in the middle of the first line is
    taken.
    """
    track = wkb_to_shape(wkb_track)

    if isinstance(track, LineString):
        mid_point = track.interpolate(0.5, normalized=True)
    elif isinstance(track, MultiLineString) and track.geoms:
        mid_point = track.geoms[0].interpolate(0.5, normalized=True)
    else:
        return None

    return ga_shape.from_shape(mid_point, srid=3857)


def wkb_to_shape(wkb_element):
    """Create a 2D Shapely shape from a WKB value.

    Create a 2D Shapely shape from a WKB value. 3D and 4D geometries
    are turned into 2D geometries.
    """
    if not isinstance(wkb_element, WKBElement):
        raise TypeError(f'expected a WKBElement, got {type(wkb_element).__name__}')
    data = bytes(wkb_element.data)
    if is_empty_wkb(data):
        # geomet cannot read empty geometries
        return GeometryCollection()
    geometry = wkb.loads(data)
    return shape(_force_2d(geometry))


def _force_2d(geojson_track):
    if geojson_track['type'].lower() == 'point':
        coords = geojson_track['coordinates']
        geojson_track['coordinates'] = [coords[0], coords[1]]
    elif geojson_track['type'].lower() == 'linestring':
        geojson_track['coordinates'] = _force_2d_coords(geojson_track['coordinates'])
    elif geojson_track['type'].lower() in ('multilinestring', 'polygon'):
        geojson_track['coordinates'] = [
            _force_2d_coords(coords) for coords in geojson_track['coordinates']
        ]
    elif geojson_track['type'].lower() == 'multipolygon':
        geojson_track['coordinates'] = [
            [_force_2d_coords(coords) for coords in polygon]
            for polygon in geojson_track['coordinates']
        ]
    else:
        raise Exception('Unexpected geometry type')
    return geojson_track


def _force_2d_coords(coords):
    return [[coord[0], coord[1]] for coord in coords]


def windowed_query(q, column, windowsize, where=None):
    """Break a Query into windows on a given column.

    "Break a Query into windows on a given column.

    Source:
    https://bitbucket.org/zzzeek/sqlalchemy/wiki/UsageRecipes/WindowedRangeQuery.

    If the query does not use eager loading `yield_per` can be used instead for
    native streaming.

    `where` is an optional list of conditions on the table of `column`: the
    windows are cut among the matching rows only (they should be the rows read by
    the query, else the windows are mostly empty). The windows still cover every
    value of the column, see `column_windows`.
    """
    for whereclause in column_windows(q.session, column, windowsize, where):
        for row in q.filter(whereclause).order_by(column):
            yield row


def chunked_query(q, column, values, chunksize):
    """Run a Query on the given column values, one chunk of values at a time."""
    # Unlike `windowed_query`, this reads only the rows of the given values:
    # the windows of `column_windows` cover the whole table.
    values = sorted(values)
    for start in range(0, len(values), chunksize):
        chunk = values[start : start + chunksize]
        yield from q.filter(column.in_(chunk)).order_by(column)


def column_windows(session, column, windowsize, where=None):
    """Return WHERE clauses that break a column into windows.

    Return a series of WHERE clauses against
    a given column that break it into windows.

    Result is an iterable of tuples, consisting of
    ((start, end), whereclause), where (start, end) are the ids.

    Requires a database that supports window functions,
    i.e. Postgresql, SQL Server, Oracle.

    `where` is an optional list of conditions: the windows are cut among the
    matching rows only. The first window has no lower bound and the last one no
    upper bound: a row that starts matching while the windows are read (e.g. a
    document whose redirection is removed) is still in a window.

    Source: https://bitbucket.org/zzzeek/sqlalchemy/wiki/UsageRecipes/WindowedRangeQuery
    """

    def int_for_range(start_id, end_id, first):
        conditions = []
        if not first:
            conditions.append(column >= start_id)
        if end_id:
            conditions.append(column < end_id)
        return and_(*conditions) if conditions else sa.true()

    subq = session.query(
        column.label('_window_col'),
        func.row_number().over(order_by=column).label('rownum'),
    )
    for condition in where or []:
        subq = subq.filter(condition)
    subq = subq.subquery()
    q = session.query(subq.c._window_col)
    if windowsize > 1:
        q = q.filter(subq.c.rownum % windowsize == 1)

    intervals = [id for (id,) in q]

    first = True
    while intervals:
        start = intervals.pop(0)
        if intervals:
            end = intervals[0]
        else:
            end = None
        yield int_for_range(start, end, first)
        first = False
