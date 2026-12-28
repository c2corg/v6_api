"""The search of the routes reachable by public transport, with Navitia.

Binds the plain modules (reachability, day_classes, hubs) to Navitia, Redis
and the database. Every Navitia call goes through `navitia_get`, counted in
the daily budget, and the answers are cached in Redis:
- the exit gates of a zone: ITINEVERT_HUBS_CACHE_DAYS (they rarely change;
  the hubs chosen by the members are part of the key: a change of them
  computes the gates again);
- the stop times of a search, by origin and class of days:
  ITINEVERT_SEARCH_CACHE_DAYS (the data of Navitia is reloaded every day, but
  the timetables of a class of days rarely change; the check of a chosen
  route with a `journeys` request uses the current data);
- the check of the access of a route, with the real timetables of the date
  (two light `journeys` requests between the address of the search and the
  stop areas of the access waypoints): not cached;

The date of a search is limited to ITINEVERT_MAX_DAYS_AHEAD days from today
(the data of Navitia cover about three months): no Navitia call for it.
"""

import json
import logging
import os
import time
import zlib
from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, any_, case, exists, func, literal, or_, select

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
    route_arrival,
    stop_times,
    uncompact,
    walking_minutes,
    waypoint_access,
)
from c2corg_api.models import DBSession
from c2corg_api.models.article import Article
from c2corg_api.models.association import Association
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.enums import article_category, public_transportation_type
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
# the last day a search can ask for (setting ITINEVERT_MAX_DAYS_AHEAD, in days
# from today): the data of Navitia cover about three months
MAX_DAYS_AHEAD_DEFAULT = 90
# a search being computed by another request: wait for it
LOCK_TTL = 120  # seconds
LOCK_WAIT = 60  # seconds

# the error of Navitia for a date out of its data (a 404)
DATE_OUT_OF_BOUNDS = 'date_out_of_bounds'

# The hubs chosen by the members: the access waypoints associated to the
# pages of the towns, the collaborative articles of soft mobility ("Depuis
# Grenoble - Changer d'approche" and its railway station), but the pages of
# the lines (their titles start with LINE_PAGE_PREFIX, their waypoints are the
# stops along the line). The town of a hub is the one of its stop area: the
# pages need no town code. The members of a town know better than Navitia how
# its people leave it. The ones within DESIGNATED_RADIUS of the centre of a search
# and in its town replace the exit gates of the rule; each is the stop area
# closest to it within DESIGNATED_STOP_RADIUS. At most MAX_GATES, the closest
# to the centre first: each one away from a gate costs a light Navitia call,
# on the first search of the town only (cached as the gates).
DESIGNATED_RADIUS = hubs_module.GATE_WIDE_RADIUS
DESIGNATED_STOP_RADIUS = 300  # meters
TOWN_PAGE_CATEGORY = 'soft_mobility'
LINE_PAGE_PREFIX = '[Ligne TC]'

_PREFIX = 'itinevert'
PARIS = ZoneInfo('Europe/Paris')


def _days_setting(name, default):
    try:
        return max(int(os.getenv(name, default)), 1)
    except ValueError:
        return default


def max_days_ahead():
    try:
        return max(
            int(os.getenv('ITINEVERT_MAX_DAYS_AHEAD', MAX_DAYS_AHEAD_DEFAULT)), 0
        )
    except ValueError:
        return MAX_DAYS_AHEAD_DEFAULT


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
    except HTTPNotFound as e:
        _refuse_date_out_of_bounds(e)


def _refuse_date_out_of_bounds(error):
    """Re-raise a date out of the data of Navitia; nothing found is no error."""
    if error.detail == DATE_OUT_OF_BOUNDS:
        raise HTTPBadRequest('date_out_of_range') from error


def _navitia_or_nothing(path, params):
    """Call Navitia, an empty answer when nothing is found (no_solution...)."""
    try:
        return _navitia(path, params) or {}
    except HTTPNotFound as e:
        _refuse_date_out_of_bounds(e)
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


def check_date(day: date, today: date):
    """Refuse a past date, or one too far ahead for the data of Navitia."""
    if day < today or day > today + timedelta(days=max_days_ahead()):
        raise HTTPBadRequest('date_out_of_range')


def _stop_areas_around(lon, lat, radius, modes=None, coverage=None):
    params = {'distance': radius, 'depth': 3, 'count': 300}
    if modes:
        params['filter'] = hubs_module.modes_filter(modes)
    coverage = coverage or coverage_of(lon, lat)
    answer = _navitia_or_nothing(
        f'coverage/{coverage}/coords/{lon};{lat}/stop_areas', params
    )
    return answer.get('stop_areas', [])


def _gates_around(lon, lat, radius):
    """Return the stop areas of the exit gates around a point.

    The long-distance lines of a coverage without them (Ile-de-France) come
    from another coverage: a second call there only.
    """
    stop_areas = _stop_areas_around(lon, lat, radius, hubs_module.GATE_MODES)
    supplement = hubs_module.SUPPLEMENTS.get(coverage_of(lon, lat))
    if supplement:
        # that coverage does not know every physical mode: Train only
        extra = _stop_areas_around(lon, lat, radius, ('Train',), supplement)
        stop_areas = stop_areas + hubs_module.supplement_stop_areas(extra)
    return stop_areas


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


def town_pages():
    """Return the query of the pages of the towns: their document ids."""
    return select(Article.document_id).where(
        Article.article_type == 'collab',
        literal(TOWN_PAGE_CATEGORY, article_category) == any_(Article.categories),
        Article.redirects_to.is_(None),
        ~exists().where(
            DocumentLocale.document_id == Article.document_id,
            DocumentLocale.title.startswith(LINE_PAGE_PREFIX, autoescape=True),
        ),
    )


def _access_points(pages, train_only=False) -> list[tuple[int, float, float, int]]:
    """Return the access waypoints associated to pages (query of their ids).

    (waypoint id, lon, lat, page id), in either direction of the association;
    the first page for a waypoint of several. Only the ones served by public
    transport: a page also links the starts of its outings (a col, a ski
    resort), which are no hub of its town. With train_only, the ones served by
    the train: its stations.
    """
    served = (
        literal('train', public_transportation_type)
        == any_(Waypoint.public_transportation_types)
        if train_only
        else func.coalesce(func.cardinality(Waypoint.public_transportation_types), 0)
        > 0
    )
    geom = func.ST_Transform(DocumentGeometry.geom, 4326)
    page = case(
        (
            Association.child_document_id == Waypoint.document_id,
            Association.parent_document_id,
        ),
        else_=Association.child_document_id,
    )
    rows = (
        DBSession.query(
            Waypoint.document_id, func.ST_X(geom), func.ST_Y(geom), func.min(page)
        )
        .select_from(Waypoint)
        .join(
            Association,
            or_(
                and_(
                    Association.parent_document_id.in_(pages),
                    Association.child_document_id == Waypoint.document_id,
                ),
                and_(
                    Association.child_document_id.in_(pages),
                    Association.parent_document_id == Waypoint.document_id,
                ),
            ),
        )
        .join(DocumentGeometry, DocumentGeometry.document_id == Waypoint.document_id)
        .filter(
            Waypoint.waypoint_type == 'access',
            Waypoint.redirects_to.is_(None),
            DocumentGeometry.geom.isnot(None),
            served,
        )
        .group_by(Waypoint.document_id, DocumentGeometry.geom)
        .all()
    )
    return [tuple(row) for row in rows]


def designated_points(lon: float, lat: float) -> list[tuple[int, float, float, int]]:
    """Return the hubs chosen by the members around a point.

    (waypoint id, lon, lat, page id): the access waypoints associated to a
    page of a town, within DESIGNATED_RADIUS, the closest first, MAX_GATES at
    most.
    """
    near = sorted(
        (distance(lon, lat, x, y), document_id, x, y, page_id)
        for document_id, x, y, page_id in _access_points(town_pages())
    )
    return [
        (document_id, x, y, page_id)
        for d, document_id, x, y, page_id in near
        if d <= DESIGNATED_RADIUS
    ][: hubs_module.MAX_GATES]


def _designated_hubs(points, gate_stop_areas, centre, insee):
    """Return the hubs of the points chosen by the members, in the town.

    A point at a group of the stop areas already found around the centre (the
    exit gates of the town) takes it; the others ask Navitia for the stop
    areas around them, every mode.
    """
    known = hubs_module.rank_hubs(gate_stop_areas, centre, insee)
    hubs: list[hubs_module.Hub] = []
    for _, lon, lat, page_id in points:
        hub = next(
            (
                h
                for h in known
                if distance(lon, lat, h.lon, h.lat) <= DESIGNATED_STOP_RADIUS
            ),
            None,
        )
        if hub is None:
            around = hubs_module.rank_hubs(
                _stop_areas_around(lon, lat, DESIGNATED_STOP_RADIUS),
                (lon, lat),
                insee,
                modes=None,
            )
            hub = min(around, key=lambda h: h.distance, default=None)
        if hub is not None and all(h.stop_area_id != hub.stop_area_id for h in hubs):
            hubs.append(
                replace(hub, distance=distance(hub.lon, hub.lat, *centre), page=page_id)
            )
    hubs.sort(key=lambda h: (-h.lines, h.distance))
    return hubs


def _gates_key(insee: str, points) -> str:
    """Return the cache key of the gates of a town: with the hubs chosen."""
    key = f'{_PREFIX}:gates:{insee}'
    if points:
        chosen = ','.join(f'{point[0]}:{point[3]}' for point in sorted(points))
        key += f':{zlib.crc32(chosen.encode()):08x}'
    return key


def town_hubs(lon: float, lat: float, insee: str | None = None):
    """Return the exit gates of the zone at a point: (insee, hubs).

    One light Navitia call, two in Ile-de-France (the long-distance lines),
    more for a zone without any gate (a wider radius, then its bus stops), and
    one per hub chosen by the members away from a gate.
    """
    r = redis_client()
    # read from the database: a change of them is a new key, so new gates
    points = designated_points(lon, lat)
    if insee:
        cached = _get_json(r, _gates_key(insee, points))
        if cached is not None:
            return insee, [hubs_module.Hub(**h) for h in cached]

    centre = (lon, lat)
    selected = []
    gate_stop_areas = []
    for radius in (hubs_module.GATE_RADIUS, hubs_module.GATE_WIDE_RADIUS):
        stop_areas = gate_stop_areas = _gates_around(lon, lat, radius)
        insee = insee or _town_of(stop_areas, lon, lat)
        selected = hubs_module.select_gates(hubs_module.rank_hubs(stop_areas, centre))
        if selected:
            break
    if not selected:
        # a small town without train or coach: its bus stops
        stop_areas = _stop_areas_around(lon, lat, hubs_module.SEARCH_RADIUS)
        insee = insee or _town_of(stop_areas, lon, lat)
        selected = hubs_module.select_hubs(
            hubs_module.rank_hubs(stop_areas, centre, insee, modes=None)
            if insee
            else []
        )
    if points and insee:
        # the hubs chosen by the members, when one at least is in the town
        selected = _designated_hubs(points, gate_stop_areas, centre, insee) or selected
    if insee:
        days = _days_setting('ITINEVERT_HUBS_CACHE_DAYS', HUBS_CACHE_DAYS_DEFAULT)
        _set_json(
            r, _gates_key(insee, points), [vars(h) for h in selected], days * 86400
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


def page_hubs(page_id: int):
    """Return the hubs of the page of a town: (centre, insee, hubs).

    The centre is the middle of the stations associated to the page (access
    waypoints served by the train): the starts of outings it also links, far
    away, would move it out of the town. The hubs are the ones of the town
    there (town_hubs): these stations, and the other access waypoints served
    by public transport the pages link around. The town of the page is kept:
    the next calls find its hubs in the cache, without any Navitia call.
    (None, None, []) for a page without any station, or which is not a page of
    a town: the interface asks to link one.
    """
    points = _access_points(
        town_pages().where(Article.document_id == page_id), train_only=True
    )
    if not points:
        return None, None, []
    lon = sum(point[1] for point in points) / len(points)
    lat = sum(point[2] for point in points) / len(points)
    r = redis_client()
    # another key when the points change: the centre moves, maybe the town
    chosen = ','.join(str(point[0]) for point in sorted(points))
    key = f'{_PREFIX}:page:{page_id}:{zlib.crc32(chosen.encode()):08x}'
    cached = _get_json(r, key)
    insee, hubs = town_hubs(lon, lat, cached and cached['insee'])
    if insee and not cached:
        days = _days_setting('ITINEVERT_HUBS_CACHE_DAYS', HUBS_CACHE_DAYS_DEFAULT)
        _set_json(r, key, {'insee': insee}, days * 86400)
    return (lon, lat), insee, hubs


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


def _closest_stop_area(waypoint_id: int):
    """Return the position (lon;lat) and the distance (km) of the closest stop area.

    The position, not the Navitia id: like `reachable`, the stop points are
    found around it, as the stop area itself can be without service.
    """
    geom = func.ST_Transform(Stoparea.geom, 4326)
    row = (
        DBSession.query(func.ST_X(geom), func.ST_Y(geom), WaypointStoparea.distance)
        .join(Stoparea, Stoparea.stoparea_id == WaypointStoparea.stoparea_id)
        .join(Waypoint, Waypoint.document_id == WaypointStoparea.waypoint_id)
        .filter(
            WaypointStoparea.waypoint_id == waypoint_id,
            Waypoint.waypoint_type == 'access',
            Stoparea.geom.isnot(None),
        )
        .order_by(WaypointStoparea.distance, Stoparea.stoparea_id)
        .first()
    )
    if row is None:
        raise HTTPBadRequest('no_stop_area')
    return f'{row[0]};{row[1]}', row[2] or 0


def _coordinates(section: dict) -> list[list[float]]:
    """Return the path of a section of a journey, [[lon, lat]...].

    Its geojson; else, for a line Navitia has no shape of, from stop to stop.
    Rounded to about a meter: the answer stays light.
    """
    points = (section.get('geojson') or {}).get('coordinates') or [
        [
            float(stop['stop_point']['coord']['lon']),
            float(stop['stop_point']['coord']['lat']),
        ]
        for stop in section.get('stop_date_times') or []
        if (stop.get('stop_point') or {}).get('coord')
    ]
    return [[round(float(lon), 5), round(float(lat), 5)] for lon, lat, *_ in points]


def _sections(day: date, journey: dict) -> list[dict]:
    """Return the sections of a Navitia journey, to show it: lines, stops, times.

    The waits are left out: the times of the sections tell them.
    """
    sections = []
    for section in journey.get('sections') or []:
        if section.get('type') == 'waiting' or 'departure_date_time' not in section:
            continue
        info = section.get('display_informations') or {}
        sections.append(
            {
                'type': section.get('type'),
                'mode': section.get('mode') or section.get('transfer_type'),
                'departure': minutes_from(day, section['departure_date_time']),
                'arrival': minutes_from(day, section['arrival_date_time']),
                'from_name': (section.get('from') or {}).get('name'),
                'to_name': (section.get('to') or {}).get('name'),
                'line': info.get('code') or info.get('label') or None,
                'commercial_mode': info.get('commercial_mode') or None,
                'physical_mode': info.get('physical_mode') or None,
                'network': info.get('network') or None,
                'direction': info.get('direction') or None,
                'color': info.get('color') or None,
                'text_color': info.get('text_color') or None,
                'coordinates': _coordinates(section),
            }
        )
    return sections


def _journey_times(day: date, journey: dict):
    return {
        'departure': minutes_from(day, journey['departure_date_time']),
        'arrival': minutes_from(day, journey['arrival_date_time']),
        'transfers': journey.get('nb_transfers', 0),
        'sections': _sections(day, journey),
    }


def check_access(
    lon: float,
    lat: float,
    day: date,
    waypoint_id: int,
    return_waypoint_id: int,
    one_way: bool = False,
):
    """Return the real arrival and departure at the access of a route.

    Two light `journeys` requests with the timetables of the date, between
    the address (lon, lat) and the position of the closest stop area of the
    waypoints (not its id: as in `reachable`, Navitia finds the served stop
    points around the position, and the walk from them is in the times of its
    journey): the earliest arrival of the outbound, the latest departure of
    the return (None when Navitia finds nothing). The times are in minutes
    from the midnight of the date, the walk from the stop area to the waypoint
    included. One request per direction, not cached; one_way: the outbound
    alone. The sections of the journeys show them (lines, stops, paths).
    """
    check_date(day, today_in_france())
    coverage = coverage_of(lon, lat)
    out_area, out_km = _closest_stop_area(waypoint_id)
    back_area, back_km = (
        (None, None) if one_way else _closest_stop_area(return_waypoint_id)
    )

    (out_start, out_end, out_seconds), (back_start, back_end, back_seconds) = windows()
    transfers = max_transfers()

    position = f'{lon};{lat}'
    stamp = day.strftime('%Y%m%d')
    path = f'coverage/{coverage}/journeys'
    outbound = _navitia_or_nothing(
        path,
        {
            'from': position,
            'to': out_area,
            'datetime': f'{stamp}T{out_start}',
            'datetime_represents': 'departure',
            'max_duration': out_seconds,
            'max_nb_transfers': transfers,
        },
    ).get('journeys', [])
    back = (
        []
        if one_way
        else _navitia_or_nothing(
            path,
            {
                'from': back_area,
                'to': position,
                'datetime': f'{stamp}T{back_end}',
                'datetime_represents': 'arrival',
                'max_duration': back_seconds,
                'max_nb_transfers': transfers,
            },
        ).get('journeys', [])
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
        'lon': lon,
        'lat': lat,
        'date': day.isoformat(),
        'waypoint': waypoint_id,
        'return_waypoint': return_waypoint_id,
        'arrival': arrival,
        'departure': departure,
        'time_on_site': time_on_site,
        'outbound': out_times,
        'return': back_times,
        'one_way': one_way,
    }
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


def reachable(stop_times_value, one_way: bool = False):
    """Return the time on site of the waypoints and routes reachable.

    one_way: the routes reached by the outbound, the return another day or
    from elsewhere; the earliest arrival first, no departure nor time on site.
    """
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
        if one_way:
            best = route_arrival(waypoint_ids, waypoints)
            if best.arrival is None:
                continue
        else:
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
    if one_way:
        # the earliest arrival first
        routes.sort(key=lambda r: (r['arrival'], r['id']))
    else:
        # the longest time on site first
        routes.sort(key=lambda r: (-r['time_on_site'], r['id']))
    return {
        'waypoints': [
            {'id': w, 'arrival': a.arrival, 'departure': a.departure}
            for w, a in sorted(waypoints.items())
        ],
        'routes': routes,
    }


def cached_route_ids(origin: str, day: date, one_way: bool = False):
    """Return the ids of the routes reachable, from a search in cache.

    (the ids of the routes whose time on site covers their duration, the ids
    of the routes of an unknown duration). The listings of the topoguide
    never call Navitia: the search is computed by /itinevert/reachable first.
    one_way: (the routes reached by the outbound, []), with no time to cover.
    """
    klass = day_class(day, known_hub(origin)['insee'])
    cached = _get_json(redis_client(), _search_key(origin, klass))
    if cached is None:
        raise HTTPBadRequest('itinevert_search_not_computed')
    if one_way:
        return [route['id'] for route in reachable(cached, True)['routes']], []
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
