"""The time on site of the waypoints and routes, from the stop times.

The answers of Navitia `journeys` without destination (outbound: the earliest
arrival at each stop point) or without origin (return, with
`datetime_represents=arrival`: the latest departure from each stop point)
weigh tens of MB. They are reduced to what the search needs: per stop point
its position and a time, in minutes from the midnight of the day of the search
(over 1440 after midnight).

The stop areas linked to the access waypoints (`waypoints_stopareas`) are
Navitia stop areas, while the answers give stop points: a stop area is joined
to the stop points around its position (`STOP_POINT_RADIUS`).
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

# the stop points of a stop area are around its position
STOP_POINT_RADIUS = 200  # meters
# the walking speed of the distances of waypoints_stopareas (Navitia's
# default, the one of scripts/public_transport)
WALKING_SPEED = 1.12  # m/s
OUTBOUND = 'outbound'
RETURN = 'return'

# the size of the cells of the spatial index of the stop points: about 1 km
_CELL = 0.01  # degrees


@dataclass(frozen=True)
class StopTime:
    """A stop point reached and its time, in minutes from midnight."""

    stop_point_id: str
    lon: float
    lat: float
    minutes: int


def minutes_from(day: date, navitia_datetime: str) -> int:
    """Return the minutes from the midnight of `day` of a Navitia datetime."""
    # a local time of the coverage, as the day
    moment = datetime.strptime(navitia_datetime, '%Y%m%dT%H%M%S')  # noqa: DTZ007
    return (moment.date() - day).days * 1440 + moment.hour * 60 + moment.minute


def stop_times(journeys: Iterable[dict], direction: str, day: date) -> list[StopTime]:
    """Return the stop times of the journeys of a Navitia `journeys` answer.

    Without destination (outbound) or without origin (return); the journeys
    may be read one by one, as the answer is parsed.

    A stop point appears once: the earliest arrival, the latest departure.
    """
    outbound = direction == OUTBOUND
    best: dict[str, StopTime] = {}
    for journey in journeys:
        place = journey['to'] if outbound else journey['from']
        stop_point = place.get('stop_point')
        if not stop_point or 'coord' not in stop_point:
            continue
        moment = journey['arrival_date_time' if outbound else 'departure_date_time']
        stop_time = StopTime(
            stop_point['id'],
            float(stop_point['coord']['lon']),
            float(stop_point['coord']['lat']),
            minutes_from(day, moment),
        )
        known = best.get(stop_time.stop_point_id)
        if (
            known is None
            or (outbound and stop_time.minutes < known.minutes)
            or (not outbound and stop_time.minutes > known.minutes)
        ):
            best[stop_time.stop_point_id] = stop_time
    return list(best.values())


def compact(times: list[StopTime]) -> list[list]:
    """Return the stop times as a list of lists, to be stored (about 1 MB)."""
    return [
        [t.stop_point_id, round(t.lon, 6), round(t.lat, 6), t.minutes] for t in times
    ]


def uncompact(rows: list[list]) -> list[StopTime]:
    return [StopTime(row[0], row[1], row[2], row[3]) for row in rows]


def distance(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Return the distance in meters between two points (equirectangular)."""
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 6371000 * math.hypot(x, y)


class StopTimeIndex:
    """The stop times of a direction, found by position."""

    def __init__(self, times: list[StopTime], direction: str):
        self.outbound = direction == OUTBOUND
        self._cells: dict[tuple[int, int], list[StopTime]] = {}
        for t in times:
            self._cells.setdefault(self._cell(t.lon, t.lat), []).append(t)

    @staticmethod
    def _cell(lon, lat):
        return int(math.floor(lon / _CELL)), int(math.floor(lat / _CELL))

    def best_around(self, lon: float, lat: float, radius: float = STOP_POINT_RADIUS):
        """Return the best time at the stop points around a position.

        The earliest arrival (outbound) or latest departure (return), None
        when none is reached.
        """
        x, y = self._cell(lon, lat)
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for t in self._cells.get((x + dx, y + dy), ()):
                    if distance(lon, lat, t.lon, t.lat) > radius:
                        continue
                    if (
                        best is None
                        or (self.outbound and t.minutes < best)
                        or (not self.outbound and t.minutes > best)
                    ):
                        best = t.minutes
        return best


@dataclass(frozen=True)
class StopAreaLink:
    """A stop area linked to an access waypoint (waypoints_stopareas)."""

    waypoint_id: int
    lon: float
    lat: float
    # the walking distance between the stop area and the waypoint
    distance_km: float


@dataclass(frozen=True)
class Access:
    """When a waypoint can be reached and left, in minutes from midnight."""

    arrival: int | None
    departure: int | None

    @property
    def time_on_site(self) -> int | None:
        if self.arrival is None or self.departure is None:
            return None
        return max(self.departure - self.arrival, 0)


def walking_minutes(distance_km: float, walking_speed: float = WALKING_SPEED) -> int:
    return math.ceil(distance_km * 1000 / walking_speed / 60)


def waypoint_access(
    links: list[StopAreaLink],
    outbound: StopTimeIndex,
    back: StopTimeIndex,
    walking_speed: float = WALKING_SPEED,
) -> dict[int, Access]:
    """Return when each waypoint can be reached and left.

    The earliest arrival at and the latest departure from each waypoint, by
    its stop areas, the walk between the stop and the waypoint included.

    The arrival and the departure may be at different stop areas of the
    waypoint.
    """
    arrivals: dict[int, int] = {}
    departures: dict[int, int] = {}
    for link in links:
        walk = walking_minutes(link.distance_km, walking_speed)
        arrival = outbound.best_around(link.lon, link.lat)
        if arrival is not None:
            arrival += walk
            if link.waypoint_id not in arrivals or arrival < arrivals[link.waypoint_id]:
                arrivals[link.waypoint_id] = arrival
        departure = back.best_around(link.lon, link.lat)
        if departure is not None:
            departure -= walk
            if (
                link.waypoint_id not in departures
                or departure > departures[link.waypoint_id]
            ):
                departures[link.waypoint_id] = departure
    return {
        waypoint_id: Access(arrivals.get(waypoint_id), departures.get(waypoint_id))
        for waypoint_id in {link.waypoint_id for link in links}
    }


@dataclass(frozen=True)
class RouteAccess:
    """The access of a route: by which waypoints, and the time on site."""

    arrival: int | None
    departure: int | None
    arrival_waypoint_id: int | None
    departure_waypoint_id: int | None

    @property
    def time_on_site(self) -> int | None:
        if self.arrival is None or self.departure is None:
            return None
        return self.departure - self.arrival


def route_access(
    access_waypoint_ids: list[int], waypoints: dict[int, Access], traverse: bool
) -> RouteAccess:
    """Return the best access of a route by its access waypoints.

    A traverse arrives by one access waypoint and leaves from another one;
    the other routes leave from the waypoint they arrived at (their access
    waypoints are alternatives: going back to another one is not given).
    """
    known = [(w, waypoints[w]) for w in access_waypoint_ids if w in waypoints]
    if traverse:
        arrivals = [(a.arrival, w) for w, a in known if a.arrival is not None]
        departures = [(a.departure, w) for w, a in known if a.departure is not None]
        arrival = min(arrivals) if arrivals else (None, None)
        departure = max(departures) if departures else (None, None)
        if (
            arrival[0] is not None
            and departure[0] is not None
            and departure[0] < arrival[0]
        ):
            return RouteAccess(None, None, None, None)
        return RouteAccess(arrival[0], departure[0], arrival[1], departure[1])

    best = None
    for w, a in known:
        on_site = a.time_on_site
        if on_site is None or a.departure < a.arrival:
            continue
        if best is None or on_site > best.time_on_site:
            best = RouteAccess(a.arrival, a.departure, w, w)
    return best or RouteAccess(None, None, None, None)


def route_arrival(access_waypoint_ids: list[int], waypoints: dict[int, Access]):
    """Return the earliest arrival at a route by its access waypoints.

    A one-way trip (the return another day, or from elsewhere): the route is
    reached by any of its access waypoints, a traverse too. No departure.
    """
    arrivals = [
        (waypoints[w].arrival, w)
        for w in access_waypoint_ids
        if w in waypoints and waypoints[w].arrival is not None
    ]
    if not arrivals:
        return RouteAccess(None, None, None, None)
    arrival, waypoint_id = min(arrivals)
    return RouteAccess(arrival, None, waypoint_id, None)


def fits(access: RouteAccess, duration_minutes: int | None) -> bool | None:
    """Return whether the time on site is long enough for the route.

    None when the duration of the route is unknown (the time on site is shown
    instead).
    """
    on_site = access.time_on_site
    if on_site is None:
        return False
    if duration_minutes is None:
        return None
    return on_site >= duration_minutes
