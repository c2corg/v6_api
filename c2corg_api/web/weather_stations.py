"""The mountain weather stations and their observations (#3065).

The contract: docs/weather-stations.md. The list of the stations is a few
hundred rows: read whole, cached once, and filtered here, so that the
parameters (a position...) make no key in Redis and no SQL.
"""

import hashlib
import json
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Path, Query, Request, Response
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api import caching
from c2corg_api.avalanche_bulletins import region_polygons
from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.httpexceptions import HTTPNotFound, HTTPServiceUnavailable
from c2corg_api.models.weather_station import WeatherObservation, WeatherStation
from c2corg_api.weather_stations.model import PLAUSIBLE, VARIABLES
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.request import parse_if_none_match
from c2corg_api.web.responses.weather_stations import (
    WeatherObservations,
    WeatherStations,
)

log = logging.getLogger(__name__)

# a browser or a proxy keeps an answer 10 minutes, revalidated with its ETag
# after that; Redis keeps it an hour, under a key that changes with the data
CACHE_CONTROL = 'public, max-age=600'
EXPIRATION = caching.REDIS_TTL[caching.cache_weather_stations]
# the list is built again at most once in this time: with sources harvested
# station by station, something changes every minute
LIST_SLOT = timedelta(minutes=10)
# without an observation for this long, a station is not listed
ACTIVE = timedelta(days=7)
EARTH_RADIUS = 6371008.8
# new_snow comes with the hours it is measured over
SERIES = (*VARIABLES[:3], 'new_snow_hours', *VARIABLES[3:])

# the hours of the 24 h precipitation which may be missing: more, and the sum
# would be too low to show
MISSING_HOURS = 2
# the feeds which give the precipitation of 24 h themselves, without hourly
# values, and the field of `extra` it is in
DAILY_PRECIPITATION = {'tirol': 'N24', 'meteoswiss': 'rre150d0'}

# What is computed for the stations (one, or all with a null `:id`):
# - the change of the snow depth over the 7 days before the latest trusted one:
#   against the trusted value nearest to 7 days before it, within a day; without
#   one (the sensor of ARPA has 3.5 days of history at its first harvest), the
#   checked depths of the provider on both ends, as they are not quite those of
#   the sensor;
# - the change over about a day: against the trusted value nearest to 24 h
#   before the latest one, between 18 and 36 h before it (an observer reads once
#   a day, not at the same time each day);
# - the precipitation of the 24 h up to the latest trusted hourly one, from the
#   values an hour apart, `null` with too many missing or doubted; else the sum
#   the provider gives (DAILY_PRECIPITATION), of its latest row;
# - the micro-region it is in, of those valid on `:day`: the smallest one where
#   two files overlap.
_DERIVED_QUERY = text(
    """
    WITH stations AS (
        SELECT id, geom,
               (latest -> 'snow_depth' ->> 'value')::float8 AS depth,
               (latest -> 'snow_depth' ->> 'time')::timestamptz AS at,
               (latest -> 'precipitation_1h' ->> 'time')::timestamptz AS rain_at,
               CAST(:daily AS jsonb) ->> provider AS daily_field
        FROM guidebook.weather_stations
        WHERE CAST(:id AS text) IS NULL OR id = :id
    )
    SELECT s.id,
           COALESCE(
               s.depth - sensor.depth::float8,
               checked_now.depth::float8 - checked_before.depth::float8
           ) AS change,
           s.depth - day_before.depth::float8 AS change_24h,
           COALESCE(hourly.total, daily.total) AS precipitation,
           COALESCE(hourly.time, daily.time) AS precipitation_at,
           region.region_id
    FROM stations s
    LEFT JOIN LATERAL (
        SELECT o.snow_depth AS depth FROM guidebook.weather_observations o
        WHERE o.station_id = s.id AND o.snow_depth IS NOT NULL
          AND o.time BETWEEN s.at - interval '192 hours'
                         AND s.at - interval '144 hours'
          AND (o.suspect IS NULL OR NOT 'snow_depth' = ANY(o.suspect))
        ORDER BY abs(extract(epoch FROM o.time - s.at) + 604800), o.time
        LIMIT 1
    ) sensor ON TRUE
    LEFT JOIN LATERAL (
        SELECT o.snow_depth_checked AS depth
        FROM guidebook.weather_observations o
        WHERE o.station_id = s.id AND o.snow_depth_checked IS NOT NULL
          AND o.time BETWEEN s.at - interval '192 hours'
                         AND s.at - interval '144 hours'
          AND (o.suspect IS NULL OR NOT 'snow_depth_checked' = ANY(o.suspect))
        ORDER BY abs(extract(epoch FROM o.time - s.at) + 604800), o.time
        LIMIT 1
    ) checked_before ON TRUE
    LEFT JOIN LATERAL (
        SELECT o.snow_depth_checked AS depth
        FROM guidebook.weather_observations o
        WHERE o.station_id = s.id AND o.snow_depth_checked IS NOT NULL
          AND o.time BETWEEN s.at - interval '24 hours'
                         AND s.at + interval '24 hours'
          AND (o.suspect IS NULL OR NOT 'snow_depth_checked' = ANY(o.suspect))
        ORDER BY abs(extract(epoch FROM o.time - s.at)), o.time
        LIMIT 1
    ) checked_now ON TRUE
    LEFT JOIN LATERAL (
        SELECT o.snow_depth AS depth FROM guidebook.weather_observations o
        WHERE o.station_id = s.id AND o.snow_depth IS NOT NULL
          AND o.time BETWEEN s.at - interval '36 hours'
                         AND s.at - interval '18 hours'
          AND (o.suspect IS NULL OR NOT 'snow_depth' = ANY(o.suspect))
        ORDER BY abs(extract(epoch FROM o.time - s.at) + 86400), o.time
        LIMIT 1
    ) day_before ON TRUE
    LEFT JOIN LATERAL (
        SELECT sum(o.precipitation_1h::numeric)::float8 AS total,
               s.rain_at AS time
        FROM guidebook.weather_observations o
        WHERE o.station_id = s.id AND o.precipitation_1h IS NOT NULL
          AND o.time > s.rain_at - interval '24 hours' AND o.time <= s.rain_at
          -- an hour apart: ARPA Piemonte gives the last hour every 30 minutes
          AND mod(extract(epoch FROM s.rain_at - o.time), 3600) = 0
          AND (o.suspect IS NULL OR NOT 'precipitation_1h' = ANY(o.suspect))
        HAVING count(*) >= :hours
    ) hourly ON TRUE
    LEFT JOIN LATERAL (
        SELECT (o.extra ->> s.daily_field)::float8 AS total, o.time
        FROM guidebook.weather_observations o
        WHERE s.rain_at IS NULL AND s.daily_field IS NOT NULL
          AND o.station_id = s.id
          AND jsonb_typeof(o.extra -> s.daily_field) = 'number'
          AND (o.extra ->> s.daily_field)::float8 BETWEEN 0 AND :most
        ORDER BY o.time DESC
        LIMIT 1
    ) daily ON TRUE
    LEFT JOIN LATERAL (
        SELECT r.region_id FROM guidebook.avalanche_regions r
        WHERE ST_Intersects(r.geom, s.geom)
          AND r.start_date <= :day AND (r.end_date IS NULL OR r.end_date > :day)
          -- the latest polygon of a region, if two are valid the same day
          AND NOT EXISTS (
              SELECT 1 FROM guidebook.avalanche_regions newer
              WHERE newer.region_id = r.region_id
                AND newer.start_date > r.start_date AND newer.start_date <= :day
                AND (newer.end_date IS NULL OR newer.end_date > :day)
          )
        ORDER BY ST_Area(r.geom), r.region_id
        LIMIT 1
    ) region ON TRUE
    """
)

# The stations of Météo-France which only repeat another: a patrol also sends
# its observation under a second station (`-S-`, at another altitude), at
# another hour. One is a repeat when each of its observations is found, with the
# same values, among those of a station within 3 km, less than 6 h apart. Found
# in the data, not by the name: one differing value, and both stations stay. A
# suspect value is not compared: the station with the trusted one stays.
# Three observations with a temperature and a humidity at least, so that two
# snowless sites are not taken for one.
_REPEATS_QUERY = text(
    """
    WITH stations AS (
        SELECT id, ST_Transform(geom, 4326) AS geom
        FROM guidebook.weather_stations
        WHERE provider = 'meteofrance' AND kind = 'manual'
    ), observed AS (
        SELECT station_id, time, jsonb_strip_nulls(jsonb_build_object(
                   'snow_depth', snow_depth, 'new_snow', new_snow,
                   'new_snow_hours', new_snow_hours,
                   'temperature', temperature, 'humidity', humidity,
                   'temperature_min', temperature_min,
                   'temperature_max', temperature_max,
                   'wind_speed', wind_speed, 'wind_direction', wind_direction,
                   'wind_gust', wind_gust,
                   'wind_gust_direction', wind_gust_direction,
                   'precipitation_1h', precipitation_1h))
               -- a suspect value is not one: it cannot stand for another's
               - COALESCE(suspect, '{}')::text[]
               - CASE WHEN 'new_snow' = ANY(suspect)
                      THEN 'new_snow_hours' ELSE '' END AS reading
        FROM guidebook.weather_observations
        WHERE station_id IN (SELECT id FROM stations)
    ), sizes AS (
        SELECT station_id, count(*) AS rows,
               count(*) FILTER (
                   WHERE reading ? 'temperature' AND reading ? 'humidity'
               ) AS telling
        FROM observed WHERE reading != '{}' GROUP BY station_id
    )
    SELECT copy.id
    FROM stations copy
    JOIN stations original ON original.id != copy.id
        AND ST_DWithin(copy.geom::geography, original.geom::geography, 3000)
    JOIN sizes c ON c.station_id = copy.id
    JOIN sizes o ON o.station_id = original.id
    -- the fuller one stays, the first id of two of the same size
    WHERE c.telling >= 3
      AND (o.rows > c.rows OR (o.rows = c.rows AND original.id < copy.id))
      AND NOT EXISTS (
          SELECT 1 FROM observed r
          WHERE r.station_id = copy.id AND r.reading != '{}'
            AND NOT EXISTS (
                SELECT 1 FROM observed s
                WHERE s.station_id = original.id
                  AND s.time BETWEEN r.time - interval '6 hours'
                                 AND r.time + interval '6 hours'
                  AND s.reading @> r.reading
            )
      )
    """
)

Bbox = Annotated[
    str | None, Query(description='`west,south,east,north` (WGS84, EPSG:4326).')
]
Snow = Annotated[
    bool, Query(description='`true`: the stations with a snow depth sensor only.')
]
ElevationMin = Annotated[
    int | None,
    Query(
        description='In metres; a station of an unknown elevation is left out.',
    ),
]
Near = Annotated[
    str | None,
    Query(
        description='`lon,lat` (WGS84): the nearest first, each with its `distance`.'
    ),
]
NearLimit = Annotated[
    int | None,
    Query(ge=1, le=100, description='With `near`: how many stations at most.'),
]
Active = Annotated[
    bool,
    Query(
        description='`false`: the stations without an observation in the last 7 '
        'days too.'
    ),
]
StationId = Annotated[
    str, Path(description='The id of a station, `meteofrance:06073005`.')
]
Days = Annotated[int, Query(ge=1, le=30, description='How many days, back from now.')]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint, summary, schema in (
        (
            '/weather-stations',
            weather_stations,
            'List the weather stations with their latest values',
            WeatherStations,
        ),
        (
            '/weather-stations/{id}/observations',
            weather_station_observations,
            'Get the last days of observations of a weather station',
            WeatherObservations,
        ),
    ):
        # described in the OpenAPI document (see web.openapi)
        endpoint.described = True
        endpoint.response_schema = schema
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.WEATHER_STATIONS],
        )


def weather_stations(
    request: Request,
    bbox: Bbox = None,
    snow: Snow = False,
    elevation_min: ElevationMin = None,
    near: Near = None,
    limit: NearLimit = None,
    active: Active = True,
):
    """Return the mountain weather stations, each with its latest values."""
    box = position = None
    if bbox is not None:
        box = _bbox(bbox)
        if box is None:
            return error_response([('querystring', 'bbox', 'invalid bbox')])
    if near is not None:
        position = _position(near)
        if position is None:
            return error_response([('querystring', 'near', 'invalid near')])
    try:
        with request_session() as session:
            count, updated = session.execute(
                select(func.count(), func.max(WeatherStation.updated_at))
            ).one()
            day, regions = _regions(session)
            features = _cached(
                f'list:{count}:{_list_time(updated)}:{day}:{regions}',
                lambda: _all_features(session, day),
            )
    except SQLAlchemyError:
        return _unavailable()

    if active:
        since = _time(datetime.now(UTC) - ACTIVE)
        # the times are all written the same way: they sort as strings
        features = [
            f
            for f in features
            if (last := f['properties']['last_observation']) and last >= since
        ]
    if box is not None:
        west, south, east, north = box
        features = [
            f
            for f in features
            if west <= f['geometry']['coordinates'][0] <= east
            and south <= f['geometry']['coordinates'][1] <= north
        ]
    if snow:
        features = [f for f in features if 'snow_depth' in f['properties']['sensors']]
    if elevation_min is not None:
        features = [
            f
            for f in features
            if (elevation := f['properties']['elevation']) is not None
            and elevation >= elevation_min
        ]
    if position is not None:
        features = sorted(
            (
                {**f, 'properties': {**f['properties'], 'distance': distance}}
                for f in features
                for distance in [
                    round(_distance(position, f['geometry']['coordinates']))
                ]
            ),
            key=lambda f: (f['properties']['distance'], f['id']),
        )[:limit]
    return _answer(request, {'type': 'FeatureCollection', 'features': features})


def _list_time(updated):
    """Return what the key of the list holds of the last change of a station.

    The current slot of 10 minutes while something changes, then the one after
    the last change: a list is at most that old, and is not built again while
    nothing changes.
    """
    if updated is None:
        return None
    return min(_slot(_now()), _slot(updated) + LIST_SLOT)


def _slot(moment):
    seconds = LIST_SLOT.total_seconds()
    return datetime.fromtimestamp(moment.timestamp() // seconds * seconds, UTC)


def _now():
    return datetime.now(UTC)


def weather_station_observations(request: Request, id: StationId, days: Days = 7):
    """Return the observations of a station over the last `days`."""
    # PostgreSQL takes no NUL in a text: no station has one
    if '\x00' in id:
        return _unknown_station()
    try:
        with request_session() as session:
            row = session.execute(
                _station_query().where(WeatherStation.id == id)
            ).one_or_none()
            if row is None:
                return _unknown_station()
            station, lon, lat = row
            day, regions = _regions(session)
            key = (
                f'observations:{station.id}:{days}:{station.updated_at}:{day}:{regions}'
            )
            data = _cached(key, lambda: _observations(session, station, days, day))
    except SQLAlchemyError:
        return _unavailable()
    return _answer(request, data)


def _station_query():
    point = func.ST_Transform(WeatherStation.geom, 4326)
    return select(WeatherStation, func.ST_X(point), func.ST_Y(point))


def _regions(session):
    """Return the day of the regions of the stations, and what changes with them."""
    # Europe/Paris, as the `region` of the partner outings
    day = datetime.now(CET).date()
    return day, region_polygons.version(session, day, None, False)


def _derived(session, day, station_id=None):
    """Return the computed properties of the stations, by id."""
    rows = session.execute(
        _DERIVED_QUERY,
        {
            'day': day,
            'id': station_id,
            'daily': json.dumps(DAILY_PRECIPITATION),
            'hours': 24 - MISSING_HOURS,
            'most': PLAUSIBLE['precipitation_1h'][1] * 24,
        },
    )
    return {
        row.id: (
            {
                'snow_depth_change_24h': _rounded(row.change_24h),
                'snow_depth_change_7d': _rounded(row.change),
                'precipitation_24h': _rounded(row.precipitation),
                'region': row.region_id,
            },
            row.precipitation_at,
        )
        for row in rows
    }


def _rounded(value):
    return None if value is None else round(value, 1)


def _all_features(session, day):
    derived = _derived(session, day)
    repeats = set(session.scalars(_REPEATS_QUERY))
    rows = session.execute(_station_query().order_by(WeatherStation.id))
    return [
        {
            'type': 'Feature',
            'id': station.id,
            'geometry': {
                'type': 'Point',
                'coordinates': [round(lon, 5), round(lat, 5)],
            },
            'properties': _properties(station, *derived[station.id]),
        }
        for station, lon, lat in rows
        if station.id not in repeats
    ]


def _properties(station, derived, precipitation_at):
    latest = {
        name: {
            'value': value['value'],
            'time': _time(datetime.fromisoformat(value['time'])),
        }
        for name, value in station.latest.items()
    }
    last = station.last_observation
    if (rain := derived['precipitation_24h']) is not None:
        latest['precipitation_24h'] = {'value': rain, 'time': _time(precipitation_at)}
        # a rain gauge read by an observer has nothing in `latest` but this
        last = precipitation_at if last is None else max(last, precipitation_at)
    return {
        'id': station.id,
        'provider': station.provider,
        'network': station.network,
        'code': station.code,
        'name': station.name,
        'country': station.country,
        'elevation': station.elevation,
        'kind': station.kind,
        'sensors': station.sensors,
        'metadata_url': station.metadata_url,
        'attribution': station.attribution,
        'license': station.license,
        'last_observation': _time(last) if last else None,
        'latest': latest,
        **derived,
    }


def _observations(session, station, days, day):
    since = datetime.now(UTC) - timedelta(days=days)
    columns = [getattr(WeatherObservation, name) for name in SERIES]
    rows = session.execute(
        select(WeatherObservation.time, WeatherObservation.suspect, *columns)
        .where(
            WeatherObservation.station_id == station.id,
            WeatherObservation.time >= since,
        )
        .order_by(WeatherObservation.time)
    ).all()
    # a row may only have fields of `extra`: nothing to draw
    rows = [row for row in rows if any(value is not None for value in row[2:])]
    series = {}
    for index, name in enumerate(SERIES, start=2):
        if not any(row[index] is not None for row in rows):
            continue
        doubted = 'new_snow' if name == 'new_snow_hours' else name
        series[name] = [
            None if doubted in (row.suspect or ()) else row[index] for row in rows
        ]
    return {
        'station': _properties(
            station, *_derived(session, day, station.id)[station.id]
        ),
        'times': [_time(row.time) for row in rows],
        'series': series,
    }


def _cached(key, creator):
    return caching.get_or_create(
        caching.cache_weather_stations,
        f'{caching.CACHE_VERSION}:{key}',
        creator,
        expiration_time=EXPIRATION,
    )


def _answer(request, data):
    content = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
    etag = f'"{hashlib.sha256(content).hexdigest()[:32]}"'
    headers = {'ETag': etag, 'Cache-Control': CACHE_CONTROL}
    sent = parse_if_none_match(request.headers.get('If-None-Match'))
    if etag.strip('"') in sent:
        return Response(status_code=304, headers=headers)
    return Response(content, media_type='application/json', headers=headers)


def _unknown_station():
    return http_error(HTTPNotFound('no such weather station'))


def _unavailable():
    log.exception('Reading the weather stations failed')
    return http_error(HTTPServiceUnavailable('the weather stations are not available'))


def _time(moment):
    return moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _numbers(value, count):
    parts = value.split(',')
    if len(parts) != count:
        return None
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    return numbers if all(math.isfinite(n) for n in numbers) else None


def _position(value):
    numbers = _numbers(value, 2)
    if numbers is None:
        return None
    lon, lat = numbers
    return (lon, lat) if -180 <= lon <= 180 and -90 <= lat <= 90 else None


def _bbox(value):
    numbers = _numbers(value, 4)
    if numbers is None:
        return None
    west, south, east, north = numbers
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        return None
    return (west, south, east, north)


def _distance(position, coordinates):
    """Return the great-circle distance in metres between two (lon, lat)."""
    lon1, lat1 = map(math.radians, position)
    lon2, lat2 = map(math.radians, coordinates)
    half = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS * math.asin(math.sqrt(half))
