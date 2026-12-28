"""The views of the search of the routes reachable by public transport."""

import re
from datetime import date

from c2corg_api.httpexceptions import HTTPBadRequest
from c2corg_api.itinevert import search
from c2corg_api.itinevert.day_classes import day_class
from c2corg_api.itinevert.hubs import order_hubs

# a Navitia stop area: the origin of a search
STOP_AREA = re.compile(r'^stop_area:[\w:.\-]{1,120}$')
INSEE = re.compile(r'^(\d{5}|2[AB]\d{3})$')


def _position(request):
    lon, lat = request.validated.get('lon'), request.validated.get('lat')
    if lon is None or lat is None:
        raise HTTPBadRequest('missing_position')
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise HTTPBadRequest('invalid_position')
    return lon, lat


def _insee(request):
    insee = request.validated.get('insee')
    if insee is not None and not INSEE.match(insee):
        raise HTTPBadRequest('invalid_insee')
    return insee


def _date(request):
    try:
        return date.fromisoformat(request.validated['date'])
    except ValueError as e:
        raise HTTPBadRequest('invalid_date') from e


def read_hubs(request):
    """Return the exit gates of the zone at a position, the best for it first.

    Each gate comes with its distance to the position (meters). With a date,
    each says whether its search of the class of days of the date is already
    computed (an immediate answer, no Navitia call), and such a gate comes
    first when it is nearly as good as the best one.

    With a page of a town instead of a position: the hubs of the page, the
    access waypoints associated to it (search.page_hubs).
    """
    page = request.validated.get('page')
    if page is not None:
        centre, insee, hubs = search.page_hubs(page)
        lon, lat = centre or (0, 0)
    else:
        lon, lat = _position(request)
        insee, hubs = search.town_hubs(lon, lat, _insee(request))
    cached = {}
    answer = {'insee': insee}
    if request.validated.get('date') and hubs:
        klass = day_class(_date(request), insee)
        cached = {
            h.stop_area_id: search.cached_search(h.stop_area_id, klass) for h in hubs
        }
        answer['day_class'] = klass.key
    answer['hubs'] = []
    for hub, distance in order_hubs(hubs, lon, lat, cached):
        item = hub.to_dict(distance)
        if cached:
            item['cached'] = cached[hub.stop_area_id]
        answer['hubs'].append(item)
    return answer


def read_reachable(request):
    """Return the waypoints and routes reachable from a hub on a date.

    The hub is one proposed by /itinevert/hubs.

    The times are in minutes from the midnight of the date: the earliest
    arrival at and the latest departure from each access waypoint (the walk
    from the stop included), and per route the best access and its time on
    site. Computed with two Navitia calls on the first search of a class of
    days, from the cache afterwards. one_way: the routes reached by the
    outbound, from the same search.
    """
    origin = request.validated['origin']
    if not STOP_AREA.match(origin):
        raise HTTPBadRequest('invalid_origin')
    day = _date(request)
    # a hub proposed by /itinevert/hubs only
    hub = search.known_hub(origin)
    search.check_date(day, search.today_in_france())
    klass, stop_times = search.search_stop_times(origin, day)
    return {
        'origin': origin,
        # registered before the name was: none until proposed again
        'origin_name': hub.get('name'),
        # where the hub is and its town, to propose its search again from the
        # cache of the hubs of the town
        'origin_lon': hub['lon'],
        'origin_lat': hub['lat'],
        'origin_insee': hub['insee'],
        'date': day.isoformat(),
        'day_class': klass.key,
        # the date the class was computed on
        'computed_on': stop_times['date'],
        **search.reachable(stop_times, bool(request.validated.get('one_way'))),
    }


def read_check(request):
    """Return the real arrival and departure at the access of a route.

    Checked from the address of the search with the timetables of the date
    (two light Navitia calls, not cached; one for a one-way trip), not with
    the class of days of /itinevert/reachable. The times are in minutes from
    the midnight of the date, the walk included.
    """
    lon, lat = _position(request)
    day = _date(request)
    waypoint = request.validated['waypoint']
    return search.check_access(
        lon,
        lat,
        day,
        waypoint,
        request.validated.get('return_waypoint') or waypoint,
        bool(request.validated.get('one_way')),
    )
