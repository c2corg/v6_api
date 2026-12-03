"""The search of the routes reachable by public transport, with Navitia.

Binds the plain modules (reachability, day_classes, hubs) to Navitia, Redis
and the database. Every Navitia call goes through `navitia_get`, counted in
the daily budget, and the answers are cached in Redis:
- the hubs of a town: ITINEVERT_HUBS_CACHE_DAYS (the hubs rarely change);
- the stop times of a search, by origin and class of days:
  ITINEVERT_SEARCH_CACHE_DAYS (the data of Navitia is reloaded every day, but
  the timetables of a class of days rarely change; the check of a chosen
  route with a `journeys` request uses the current data);
- the check of the access of a route, with the real timetables of the date
  (two light `journeys` requests between the hub and the stop areas of the
  access waypoints): CHECK_CACHE seconds;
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
    minutes_from,
    route_access,
    stop_times,
    uncompact,
    walking_minutes,
    waypoint_access,
)
from c2corg_api.models import DBSession
from c2corg_api.models.association import Association
from c2corg_api.models.route import Route
from c2corg_api.models.stoparea import Stoparea
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.views.coverage import get_coverage
from c2corg_api.views.navitia import (
    BASE_URL,
    navitia_get,
    navitia_get_items,
    redis_client,
)

log = logging.getLogger(__name__)

# The day explored: the outbound leaves the hub in OUTBOUND_WINDOW, the
# return leaves the stops in RETURN_WINDOW (settings ITINEVERT_OUTBOUND_WINDOW
# and ITINEVERT_RETURN_WINDOW, `HH:MM-HH:MM`). Navitia's max_duration is a
# window from the time asked, the wait included: a wider window reaches more
# stops but weighs more (a return window of 10 hours timed out at Navitia, 5
# hours answered 48 and 68 MB from Grenoble). Navitia gives every journey of
# the return the time asked as arrival: the stops a narrower return loses
# cannot be measured, the return keeps 5 hours. An outbound until 10:00 only
# would lose the valleys whose morning coach arrives after 10:00.
OUTBOUND_WINDOW_DEFAULT = '06:00-11:00'
RETURN_WINDOW_DEFAULT = '16:00-21:00'
# The transfers of a journey (setting ITINEVERT_MAX_TRANSFERS): fewer bound
# the computation of Navitia and the stops reached (3 kept the 40 routes of a
# sample around Grenoble). Navitia's default is 10.
MAX_TRANSFERS_DEFAULT = 3

SEARCH_CACHE_DAYS_DEFAULT = 90
HUBS_CACHE_DAYS_DEFAULT = 365
COVERAGE_CACHE = 86400  # seconds
CHECK_CACHE = 3600  # seconds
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


def _window(name, default):
    """Return a window of a setting: (start HHMMSS, end HHMMSS, seconds)."""
    for value in (os.getenv(name, default), default):
        try:
            start, end = (
                datetime.strptime(t.strip(), '%H:%M')  # noqa: DTZ007
                for t in value.split('-')
            )
        except ValueError:
            continue
        seconds = int((end - start).total_seconds())
        if seconds > 0:
            return start.strftime('%H%M%S'), end.strftime('%H%M%S'), seconds
    raise ValueError(default)


def max_transfers():
    try:
        return max(int(os.getenv('ITINEVERT_MAX_TRANSFERS', MAX_TRANSFERS_DEFAULT)), 0)
    except ValueError:
        return MAX_TRANSFERS_DEFAULT


def windows():
    """Return the outbound and return windows."""
    return (
        _window('ITINEVERT_OUTBOUND_WINDOW', OUTBOUND_WINDOW_DEFAULT),
        _window('ITINEVERT_RETURN_WINDOW', RETURN_WINDOW_DEFAULT),
    )


def _api_key():
    api_key = os.getenv('NAVITIA_API_KEY')
    if not api_key:
        raise HTTPInternalServerError('Navitia API config is missing')
    return api_key


def _navitia(path, params):
    return navitia_get(
        f'{BASE_URL}/{path}', params=params, headers={'Authorization': _api_key()}
    )


def _journeys(path, params):
    """Yield the journeys of a Navitia answer, none when nothing is found.

    Parsed while read: the answer of a journeys request without destination
    weighs tens of megabytes.
    """
    try:
        yield from navitia_get_items(
            f'{BASE_URL}/{path}',
            'journeys.item',
            params=params,
            headers={'Authorization': _api_key()},
        )
    except HTTPNotFound:
        return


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
        # the hubs a search can start from: the ones proposed
        for hub in selected:
            _set_json(
                r,
                f'{_PREFIX}:hub:{hub.stop_area_id}',
                {'lon': hub.lon, 'lat': hub.lat, 'insee': insee, 'name': hub.name},
                days * 86400,
            )
    return insee, selected


def known_hub(origin: str) -> dict:
    """Return a hub proposed by town_hubs: {lon, lat, insee, name}.

    A search starts from a hub proposed only: no search from anywhere, and
    the cache of a hub is computed from its own position.
    """
    hub = _get_json(redis_client(), f'{_PREFIX}:hub:{origin}')
    if hub is None:
        raise HTTPBadRequest('unknown_hub')
    return hub


def _search_key(origin, klass: DayClass):
    # a Navitia stop area is in one coverage; the windows and the transfers
    # explored are part of the search
    (out_start, out_end, _), (back_start, back_end, _) = windows()
    explored = (
        f'{out_start[:4]}-{out_end[:4]}.{back_start[:4]}-{back_end[:4]}'
        f'.t{max_transfers()}'
    )
    return f'{_PREFIX}:search:{origin}:{explored}:{klass.key}'


def cached_search(origin, klass) -> bool:
    return bool(redis_client().exists(_search_key(origin, klass)))


def _fetch_stop_times(hub, day: date):
    """Return the stop times of a day from a hub: two heavy calls.

    From the position of the hub rather than its stop area: Navitia repeats the
    stop area of the origin, with all its lines, in each of the thousands of
    journeys (ten times the weight).
    """
    coverage = coverage_of(hub['lon'], hub['lat'])
    position = f'{hub["lon"]};{hub["lat"]}'
    stamp = day.strftime('%Y%m%d')
    (out_start, _, out_seconds), (_, back_end, back_seconds) = windows()
    transfers = max_transfers()
    outbound = _journeys(
        f'coverage/{coverage}/journeys',
        {
            'from': position,
            'datetime': f'{stamp}T{out_start}',
            'datetime_represents': 'departure',
            'max_duration': out_seconds,
            'max_nb_transfers': transfers,
        },
    )
    outbound_times = compact(stop_times(outbound, OUTBOUND, day))
    back = _journeys(
        f'coverage/{coverage}/journeys',
        {
            'to': position,
            'datetime': f'{stamp}T{back_end}',
            'datetime_represents': 'arrival',
            'max_duration': back_seconds,
            'max_nb_transfers': transfers,
        },
    )
    return {
        'date': day.isoformat(),
        OUTBOUND: outbound_times,
        RETURN: compact(stop_times(back, RETURN, day)),
    }


def search_stop_times(origin: str, day: date):
    """Return the stop times of the class of days of a date, from the cache.

    The first search of a class computes it on its date; the requests asking
    for it meanwhile wait for it rather than calling Navitia again.
    """
    hub = known_hub(origin)
    klass = day_class(day, hub['insee'])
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
        value = _fetch_stop_times(hub, day)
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


def _closest_stop_areas(waypoint_id: int, limit: int = 3):
    """Return the closest stop areas of a waypoint, closest first.

    A list of (Navitia id, distance in km), without duplicates (several rows
    can share a Navitia id: the first, so the closest, is kept).
    """
    rows = (
        DBSession.query(Stoparea.navitia_id, WaypointStoparea.distance)
        .join(Stoparea, Stoparea.stoparea_id == WaypointStoparea.stoparea_id)
        .join(Waypoint, Waypoint.document_id == WaypointStoparea.waypoint_id)
        .filter(
            WaypointStoparea.waypoint_id == waypoint_id,
            Waypoint.waypoint_type == 'access',
            Stoparea.navitia_id.isnot(None),
        )
        .order_by(WaypointStoparea.distance, Stoparea.stoparea_id)
        .all()
    )
    candidates = {}
    for navitia_id, km in rows:
        candidates.setdefault(navitia_id, km or 0)
    if not candidates:
        raise HTTPBadRequest('no_stop_area')
    return list(candidates.items())[:limit]


def _first_journeys(path, candidates, params, place):
    """Return the journeys and the walk (km) of the first candidate served.

    A stop area can be not served at the date (a 404 of Navitia, an empty
    answer): the next candidate is tried. The other errors are raised.
    """
    for navitia_id, km in candidates:
        journeys = _navitia_or_nothing(path, {**params, place: navitia_id}).get(
            'journeys', []
        )
        if journeys:
            return journeys, km
    return [], 0


def _journey_times(day: date, journey: dict):
    return {
        'departure': minutes_from(day, journey['departure_date_time']),
        'arrival': minutes_from(day, journey['arrival_date_time']),
        'transfers': journey.get('nb_transfers', 0),
    }


def check_access(origin, day: date, waypoint_id: int, return_waypoint_id: int):
    """Return the real arrival and departure at the access of a route.

    Two light `journeys` requests with the timetables of the date, between
    the hub and the closest stop area of the waypoints: the earliest arrival
    of the outbound, the latest departure of the return (None when Navitia
    finds nothing). The times are in minutes from the midnight of the date,
    the walk from the stop included. Cached an hour.

    Each direction tries the closest stop areas of the waypoint in order and
    keeps the first one with a journey: one Navitia request in the normal
    case, up to 3 per direction (so 6 in all) in the worst case.
    """
    hub = known_hub(origin)
    coverage = coverage_of(hub['lon'], hub['lat'])
    check_date(day, coverage, today_in_france())
    out_areas = _closest_stop_areas(waypoint_id)
    back_areas = _closest_stop_areas(return_waypoint_id)

    (out_start, out_end, out_seconds), (back_start, back_end, back_seconds) = windows()
    transfers = max_transfers()
    r = redis_client()
    key = (
        f'{_PREFIX}:check:{origin}:{day.isoformat()}:{waypoint_id}:'
        f'{return_waypoint_id}:{out_start[:4]}-{out_end[:4]}.'
        f'{back_start[:4]}-{back_end[:4]}.t{transfers}'
    )
    cached = _get_json(r, key)
    if cached is not None:
        return cached

    position = f'{hub["lon"]};{hub["lat"]}'
    stamp = day.strftime('%Y%m%d')
    path = f'coverage/{coverage}/journeys'
    outbound, out_km = _first_journeys(
        path,
        out_areas,
        {
            'from': position,
            'datetime': f'{stamp}T{out_start}',
            'datetime_represents': 'departure',
            'max_duration': out_seconds,
            'max_nb_transfers': transfers,
        },
        'to',
    )
    back, back_km = _first_journeys(
        path,
        back_areas,
        {
            'to': position,
            'datetime': f'{stamp}T{back_end}',
            'datetime_represents': 'arrival',
            'max_duration': back_seconds,
            'max_nb_transfers': transfers,
        },
        'from',
    )

    out_journey = min(outbound, key=lambda j: j['arrival_date_time'], default=None)
    back_journey = max(back, key=lambda j: j['departure_date_time'], default=None)
    out_times = _journey_times(day, out_journey) if out_journey else None
    back_times = _journey_times(day, back_journey) if back_journey else None
    arrival = out_times['arrival'] + walking_minutes(out_km) if out_times else None
    departure = (
        back_times['departure'] - walking_minutes(back_km) if back_times else None
    )
    time_on_site = (
        departure - arrival
        if arrival is not None and departure is not None and departure > arrival
        else None
    )
    value = {
        'origin': origin,
        'date': day.isoformat(),
        'waypoint': waypoint_id,
        'return_waypoint': return_waypoint_id,
        'arrival': arrival,
        'departure': departure,
        'time_on_site': time_on_site,
        'outbound': out_times,
        'return': back_times,
    }
    _set_json(r, key, value, CHECK_CACHE)
    return value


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


def cached_route_ids(origin: str, day: date):
    """Return the ids of the routes reachable, from a search in cache.

    (the ids of the routes whose time on site covers their duration, the ids
    of the routes of an unknown duration). The listings of the topoguide
    never call Navitia: the search is computed by /itinevert/reachable first.
    """
    klass = day_class(day, known_hub(origin)['insee'])
    cached = _get_json(redis_client(), _search_key(origin, klass))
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
