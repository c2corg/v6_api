"""The search of the routes reachable by public transport, with Navitia.

Binds the plain modules (reachability, day_classes, hubs) to Navitia, Redis
and the database. Every Navitia call goes through `navitia_get`, counted in
the daily budget, and the answers are cached in Redis:
- the hubs of a town: ITINEVERT_HUBS_CACHE_DAYS (the hubs rarely change);
- the stop times of a search, by origin and class of days:
  ITINEVERT_SEARCH_CACHE_DAYS (the data of Navitia is reloaded every day, but
  the timetables of a class of days rarely change; the check of a chosen
  route with a `journeys` request uses the current data);
- the validity period of the data of a coverage: a day.
"""

import json
import logging
import os
import time
import zlib
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_

from c2corg_api.httpexceptions import (
    HTTPBadRequest,
    HTTPInternalServerError,
    HTTPNotFound,
    HTTPServiceUnavailable,
)
from c2corg_api.itinevert import hubs as hubs_module
from c2corg_api.itinevert.day_classes import DayClass, day_class
from c2corg_api.itinevert.reachability import (
    OUTBOUND,
    RETURN,
    StopAreaLink,
    StopTimeIndex,
    compact,
    distance,
    route_access,
    stop_times,
    uncompact,
    waypoint_access,
)
from c2corg_api.models import DBSession
from c2corg_api.models.association import Association
from c2corg_api.models.route import Route
from c2corg_api.models.stoparea import Stoparea
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.views.coverage import get_coverage
from c2corg_api.views.navitia import BASE_URL, navitia_get, redis_client

log = logging.getLogger(__name__)

# the whole day explored: the departures from the origin after
# EARLIEST_DEPARTURE, the arrivals back before LATEST_ARRIVAL, journeys of at
# most MAX_DURATION
EARLIEST_DEPARTURE = '060000'
LATEST_ARRIVAL = '220000'
MAX_DURATION = 4 * 3600  # seconds

SEARCH_CACHE_DAYS_DEFAULT = 90
HUBS_CACHE_DAYS_DEFAULT = 365
COVERAGE_CACHE = 86400  # seconds
# a search being computed by another request: wait for it
LOCK_TTL = 120  # seconds
LOCK_WAIT = 60  # seconds

_PREFIX = 'itinevert'
PARIS = ZoneInfo('Europe/Paris')


def _days_setting(name, default):
    try:
        return max(int(os.getenv(name, default)), 1)
    except ValueError:
        return default


def _api_key():
    api_key = os.getenv('NAVITIA_API_KEY')
    if not api_key:
        raise HTTPInternalServerError('Navitia API config is missing')
    return api_key


def _navitia(path, params):
    return navitia_get(
        f'{BASE_URL}/{path}', params=params, headers={'Authorization': _api_key()}
    )


def _navitia_or_nothing(path, params):
    """Call Navitia, an empty answer when nothing is found (no_solution...)."""
    try:
        return _navitia(path, params) or {}
    except HTTPNotFound:
        return {}


def _get_json(r, key):
    raw = r.get(key)
    return None if raw is None else json.loads(zlib.decompress(raw))


def _set_json(r, key, value, seconds):
    r.set(key, zlib.compress(json.dumps(value).encode()), ex=seconds)


def coverage_of(lon: float, lat: float) -> str:
    coverage = get_coverage(lon, lat)
    if not coverage:
        raise HTTPBadRequest('no_coverage')
    return coverage


def coverage_end(coverage: str) -> date:
    """Return the last day of the timetables of a coverage (a light call)."""
    r = redis_client()
    key = f'{_PREFIX}:coverage_end:{coverage}'
    cached = r.get(key)
    if cached is None:
        region = _navitia(f'coverage/{coverage}', None)['regions'][0]
        cached = region['end_production_date'].encode()
        r.set(key, cached, ex=COVERAGE_CACHE)
    return datetime.strptime(cached.decode(), '%Y%m%d').date()  # noqa: DTZ007


def check_date(day: date, coverage: str, today: date):
    """Refuse a date out of the timetables known by Navitia."""
    if day < today or day > coverage_end(coverage):
        raise HTTPBadRequest('date_out_of_range')


def _stop_areas_around(lon, lat, with_filter):
    params = {
        'distance': hubs_module.SEARCH_RADIUS,
        'depth': 3,
        'count': 300,
    }
    if with_filter:
        params['filter'] = hubs_module.hub_modes_filter()
    answer = _navitia_or_nothing(
        f'coverage/{coverage_of(lon, lat)}/coords/{lon};{lat}/stop_areas', params
    )
    return answer.get('stop_areas', [])


def _town_of(stop_areas, lon, lat):
    """Return the INSEE code of the town of the stop area closest to a point."""
    closest = min(
        (s for s in stop_areas if 'coord' in s),
        key=lambda s: distance(
            lon, lat, float(s['coord']['lon']), float(s['coord']['lat'])
        ),
        default=None,
    )
    if closest is None:
        return None
    return next(
        (
            a['insee']
            for a in closest.get('administrative_regions', [])
            if a.get('insee')
        ),
        None,
    )


def town_hubs(lon: float, lat: float, insee: str | None = None):
    """Return the hubs of the town at a point: (insee, hubs).

    One light Navitia call, two for a small town served by buses only.
    """
    r = redis_client()
    key = f'{_PREFIX}:hubs:{insee}' if insee else None
    if key:
        cached = _get_json(r, key)
        if cached is not None:
            return insee, [hubs_module.Hub(**h) for h in cached]

    centre = (lon, lat)
    stop_areas = _stop_areas_around(lon, lat, with_filter=True)
    insee = insee or _town_of(stop_areas, lon, lat)
    ranked = hubs_module.rank_hubs(stop_areas, insee, centre) if insee else []
    if not ranked:
        # a small town without train, tramway or coach: its bus stops
        stop_areas = _stop_areas_around(lon, lat, with_filter=False)
        insee = insee or _town_of(stop_areas, lon, lat)
        ranked = hubs_module.rank_hubs(stop_areas, insee, centre) if insee else []
    selected = hubs_module.select_hubs(ranked)
    if insee:
        days = _days_setting('ITINEVERT_HUBS_CACHE_DAYS', HUBS_CACHE_DAYS_DEFAULT)
        _set_json(
            r, f'{_PREFIX}:hubs:{insee}', [vars(h) for h in selected], days * 86400
        )
    return insee, selected


def _search_key(origin, klass: DayClass):
    # a Navitia stop area is in one coverage
    return f'{_PREFIX}:search:{origin}:{klass.key}'


def cached_search(origin, klass) -> bool:
    return bool(redis_client().exists(_search_key(origin, klass)))


def _fetch_stop_times(coverage, origin, day: date):
    """Return the stop times of a day from an origin: two heavy calls."""
    stamp = day.strftime('%Y%m%d')
    outbound = _navitia_or_nothing(
        f'coverage/{coverage}/journeys',
        {
            'from': origin,
            'datetime': f'{stamp}T{EARLIEST_DEPARTURE}',
            'datetime_represents': 'departure',
            'max_duration': MAX_DURATION,
        },
    )
    back = _navitia_or_nothing(
        f'coverage/{coverage}/journeys',
        {
            'to': origin,
            'datetime': f'{stamp}T{LATEST_ARRIVAL}',
            'datetime_represents': 'arrival',
            'max_duration': MAX_DURATION,
        },
    )
    return {
        'date': day.isoformat(),
        OUTBOUND: compact(stop_times(outbound, OUTBOUND, day)),
        RETURN: compact(stop_times(back, RETURN, day)),
    }


def search_stop_times(coverage: str, origin: str, day: date, insee: str | None):
    """Return the stop times of the class of days of a date, from the cache.

    The first search of a class computes it on its date; the requests asking
    for it meanwhile wait for it rather than calling Navitia again.
    """
    klass = day_class(day, insee)
    r = redis_client()
    key = _search_key(origin, klass)
    lock = f'{key}:lock'
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        cached = _get_json(r, key)
        if cached is not None:
            return klass, cached
        if r.set(lock, 1, nx=True, ex=LOCK_TTL):
            break
        if time.monotonic() > deadline:
            raise HTTPServiceUnavailable('itinevert_search_busy')
        time.sleep(1)
    try:
        value = _fetch_stop_times(coverage, origin, day)
        days = _days_setting('ITINEVERT_SEARCH_CACHE_DAYS', SEARCH_CACHE_DAYS_DEFAULT)
        _set_json(r, key, value, days * 86400)
        log.info(
            'itinevert search computed: %s %s, %d / %d stop points',
            origin,
            klass.key,
            len(value[OUTBOUND]),
            len(value[RETURN]),
        )
        return klass, value
    finally:
        r.delete(lock)


def stop_area_links():
    """Return the stop areas linked to the access waypoints."""
    geom = func.ST_Transform(Stoparea.geom, 4326)
    rows = (
        DBSession.query(
            WaypointStoparea.waypoint_id,
            func.ST_X(geom),
            func.ST_Y(geom),
            WaypointStoparea.distance,
        )
        .join(Stoparea, Stoparea.stoparea_id == WaypointStoparea.stoparea_id)
        .join(Waypoint, Waypoint.document_id == WaypointStoparea.waypoint_id)
        .filter(Waypoint.waypoint_type == 'access', Stoparea.geom.isnot(None))
        .distinct()
        .all()
    )
    return [StopAreaLink(w, lon, lat, d) for w, lon, lat, d in rows]


def routes_of_waypoints(waypoint_ids):
    """Return the routes of access waypoints.

    {route_id: (waypoint ids, traverse, duration in minutes)}
    """
    # the associations in both directions: the waypoint is the parent, or
    # the route is
    waypoint_id = case(
        (
            Association.parent_document_id == Route.document_id,
            Association.child_document_id,
        ),
        else_=Association.parent_document_id,
    )
    rows = (
        DBSession.query(
            Route.document_id,
            waypoint_id,
            Route.route_types,
            Route.calculated_duration,
        )
        .join(
            Association,
            or_(
                and_(
                    Association.child_document_id == Route.document_id,
                    Association.parent_document_id.in_(waypoint_ids),
                ),
                and_(
                    Association.parent_document_id == Route.document_id,
                    Association.child_document_id.in_(waypoint_ids),
                ),
            ),
        )
        .filter(Route.redirects_to.is_(None))
        .all()
    )
    routes = {}
    for route_id, waypoint_id, route_types, duration in rows:
        waypoints, _, _ = routes.setdefault(
            route_id,
            (
                [],
                'traverse' in (route_types or []),
                round(duration * 24 * 60) if duration else None,
            ),
        )
        waypoints.append(waypoint_id)
    return routes


def reachable(stop_times_value):
    """Return the time on site of the waypoints and routes reachable."""
    outbound = StopTimeIndex(uncompact(stop_times_value[OUTBOUND]), OUTBOUND)
    back = StopTimeIndex(uncompact(stop_times_value[RETURN]), RETURN)
    access = waypoint_access(stop_area_links(), outbound, back)
    waypoints = {
        w: a
        for w, a in access.items()
        if a.arrival is not None or a.departure is not None
    }
    routes = []
    for route_id, (waypoint_ids, traverse, duration) in routes_of_waypoints(
        list(waypoints)
    ).items():
        best = route_access(waypoint_ids, waypoints, traverse)
        if best.time_on_site is None:
            continue
        routes.append(
            {
                'id': route_id,
                'arrival': best.arrival,
                'departure': best.departure,
                'arrival_waypoint_id': best.arrival_waypoint_id,
                'departure_waypoint_id': best.departure_waypoint_id,
                'time_on_site': best.time_on_site,
                # in minutes, None when unknown
                'duration': duration,
            }
        )
    # the longest time on site first
    routes.sort(key=lambda r: (-r['time_on_site'], r['id']))
    return {
        'waypoints': [
            {'id': w, 'arrival': a.arrival, 'departure': a.departure}
            for w, a in sorted(waypoints.items())
        ],
        'routes': routes,
    }


def cached_route_ids(origin: str, day: date, insee: str | None):
    """Return the ids of the routes reachable, from a search in cache.

    (the ids of the routes whose time on site covers their duration, the ids
    of the routes of an unknown duration). The listings of the topoguide
    never call Navitia: the search is computed by /itinevert/reachable first.
    """
    cached = _get_json(redis_client(), _search_key(origin, day_class(day, insee)))
    if cached is None:
        raise HTTPBadRequest('itinevert_search_not_computed')
    fitting, unknown = [], []
    for route in reachable(cached)['routes']:
        if route['duration'] is None:
            unknown.append(route['id'])
        elif route['time_on_site'] >= route['duration']:
            fitting.append(route['id'])
    return fitting, unknown


def today_in_france():
    """Return the current day in France, the day of the timetables."""
    return datetime.now(PARIS).date()
