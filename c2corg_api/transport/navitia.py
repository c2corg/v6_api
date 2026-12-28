"""Planned timetables of the public transport, read from Navitia.

Navitia is paid per request, so everything here is meant to be cached by the
caller: the functions take a ``cached(kind, key, creator)`` callable, and make
one request per creator. The map gives the Navitia id of a line or a stop
(transport_tiles/match.py), checked by the caller (network.py): a timetable is
one request. The requests count in the daily budget of the API (see
views/navitia.py), and in a lower one of the timetables (``budget``).

Only the planned timetables are asked for (``data_freshness=base_schedule``):
real time is not needed to know whether a line runs.
"""

import datetime
import logging
import os
import re
import zoneinfo
from urllib.parse import quote

import requests

from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.views import navitia as navitia_views

log = logging.getLogger(__name__)

BASE_URL = navitia_views.BASE_URL
# seconds to connect, then to answer: less than the lock of the cache (see
# caching.LOCK_TIMEOUT), or a second click would pay the same request again
TIMEOUT = (5, 15)

SEARCH_DAYS = 30

# Navitia marks the trips that run on demand (to book beforehand) with these
ON_DEMAND_STOP_TIME = 'on_demand_transport'
ON_DEMAND_TRIP_PREFIX = 'odt'


# why Navitia answers 404: an id it does not have (any more), or a day beyond
# the timetables published
UNKNOWN_OBJECT = 'unknown_object'
NO_TIMETABLE_YET = 'date_out_of_bounds'


class NavitiaError(Exception):
    """A failure with a HTTP status and a short code, for the API to answer with."""

    def __init__(self, status, code, headers=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.headers = headers


def paris_today():
    """Today in Paris: the day of the timetables of the lines of the Alps."""
    return datetime.datetime.now(zoneinfo.ZoneInfo('Europe/Paris')).date()


class DailyBudget:
    """Caps the number of requests sent to Navitia each day.

    ``counter`` increments a number by day and returns the new value (see
    web/transport.py, it lives in Redis). Without counter, nothing is capped.
    """

    def __init__(self, limit, counter=None, today=paris_today):
        self.limit = limit
        self.counter = counter
        self.today = today

    def consume(self):
        if not self.limit or self.counter is None:
            return
        try:
            used = self.counter(self.today().isoformat())
        except Exception:
            # a counter that is down must not stop the timetables
            log.warning('Navitia request counter failed', exc_info=True)
            return
        if used > self.limit:
            raise NavitiaError(429, 'daily_budget_reached')


budget = DailyBudget(limit=0)


def error_id(response):
    """Return the id of the error of an answer of Navitia, if it has one."""
    try:
        return response.json()['error']['id']
    except ValueError, KeyError, TypeError:
        return None


def get_json(path, params=None):
    """One request to Navitia."""
    api_key = os.getenv('NAVITIA_API_KEY')
    if not api_key:
        raise NavitiaError(500, 'navitia_not_configured')
    budget.consume()
    try:
        # the budget of all the calls of the API, and the kill switch
        navitia_views.consume_navitia_budget()
    except HTTPServiceUnavailable as error:
        raise NavitiaError(503, error.detail, error.headers) from error
    try:
        response = requests.get(
            BASE_URL + path,
            params=params,
            headers={'Authorization': api_key},
            timeout=TIMEOUT,
        )
    except requests.exceptions.RequestException as error:
        log.warning('Navitia request failed: %s', error)
        raise NavitiaError(504, 'navitia_unavailable') from error
    if response.status_code == 404:
        raise NavitiaError(404, error_id(response) or UNKNOWN_OBJECT)
    if response.status_code == 400:
        raise NavitiaError(400, 'invalid_param')
    if not response.ok:
        log.warning('Navitia answered %s on %s', response.status_code, path)
        raise NavitiaError(502, 'navitia_error')
    return response.json()


def parse_date_time(value):
    """'20261026T060500' as (date, 'HH:MM'), or None."""
    match = re.fullmatch(r'(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})\d{2}', value or '')
    if not match:
        return None
    year, month, day, hour, minute = (int(group) for group in match.groups())
    try:
        return datetime.date(year, month, day), f'{hour:02d}:{minute:02d}'
    except ValueError:
        return None


def navitia_date(date):
    return date.strftime('%Y%m%dT000000')


def region_of(lon, lat, cached):
    """Navitia coverage of a point (fr-se, ch, it...), kept for a long time."""
    key = f'{lon:.2f};{lat:.2f}'

    def create():
        regions = get_json(f'/coord/{lon};{lat}').get('regions') or []
        if not regions:
            raise NavitiaError(404, 'no_coverage')
        return regions[0]

    return cached('region', key, create)


def stop_schedules(region, stop_area_id, date, days=1, per_schedule=300):
    return get_json(
        f'/coverage/{region}/stop_areas/{quote(stop_area_id, safe="")}/stop_schedules',
        {
            'from_datetime': navitia_date(date),
            'duration': 86400 * days,
            'data_freshness': 'base_schedule',
            'items_per_schedule': per_schedule,
            'count': 50,
        },
    )


def parse_stop_schedules(data, date):
    """Read the lines of a stop with their departures of the day, as 'HH:MM'."""
    lines = []
    for schedule in data.get('stop_schedules', []):
        info = schedule.get('display_informations') or {}
        route = schedule.get('route') or {}
        line = route.get('line') or {}
        times = []
        on_demand = []
        for date_time in schedule.get('date_times', []):
            parsed = parse_date_time(date_time.get('date_time'))
            if parsed and parsed[0] == date:
                times.append(parsed[1])
                if ON_DEMAND_STOP_TIME in (
                    date_time.get('additional_informations') or []
                ):
                    on_demand.append(parsed[1])
        lines.append(
            {
                'line_id': line.get('id'),
                'route_id': route.get('id'),
                'code': info.get('code') or info.get('label'),
                'name': info.get('name'),
                'color': info.get('color'),
                'text_color': info.get('text_color'),
                'network': info.get('network'),
                'mode': info.get('commercial_mode'),
                'direction': info.get('direction'),
                'departures': sorted(set(times)),
                'on_demand': sorted(set(on_demand)),
            }
        )
    lines.sort(key=lambda line: (not line['departures'], line['code'] or ''))
    return lines


def next_running_date(data, after):
    """First day after `after` with a departure, in a wide search of stop_schedules."""
    dates = set()
    for schedule in data.get('stop_schedules', []):
        for date_time in schedule.get('date_times', []):
            parsed = parse_date_time(date_time.get('date_time'))
            if parsed and parsed[0] > after:
                dates.add(parsed[0])
    return min(dates).isoformat() if dates else None


def timetable_of(kind, key, cached, read):
    """Return a timetable, ``read`` from Navitia by one request and then kept.

    None when Navitia does not have the line or the stop any more. A day that
    Navitia has no timetable for yet gives ``published: False``: asked again the
    next day, as the timetables may have come out since.
    """
    today = paris_today().isoformat()

    def create():
        try:
            return {**read(), 'published': True}
        except NavitiaError as error:
            if error.code == UNKNOWN_OBJECT:
                return None
            if error.code != NO_TIMETABLE_YET:
                raise
        return {**read({}), 'published': False, 'asked_on': today}

    timetable = cached(kind, key, create)
    if timetable and timetable.get('asked_on', today) != today:
        timetable = cached(kind, f'{key}|{today}', create)
    if timetable:
        timetable = {k: v for k, v in timetable.items() if k != 'asked_on'}
    return timetable


def stop_timetable(stop, date, cached, search_next=False):
    """Return the departures of a stop (network.KnownStop) on a day.

    None if Navitia lost the stop. ``search_next``: when nothing runs that day,
    search the next day of service (one more request).
    """
    stop_area_id = stop.navitia_id
    region = stop.region or region_of(stop.lon, stop.lat, cached)
    key = f'{region}|{stop_area_id}|{date}'

    def read(data=None):
        if data is None:
            data = stop_schedules(region, stop_area_id, date)
        return {
            'date': date.isoformat(),
            'lines': parse_stop_schedules(data, date),
            'next_date': None,
        }

    def next_date():
        wide = stop_schedules(
            region, stop_area_id, date, days=SEARCH_DAYS, per_schedule=1
        )
        return next_running_date(wide, date)

    timetable = timetable_of('stop', key, cached, read)
    if timetable is None:
        return None
    if (
        search_next
        and timetable['published']
        and not any(line['departures'] for line in timetable['lines'])
    ):
        timetable['next_date'] = cached('stop_next', key, next_date)
    return {
        'stop_area': {
            'id': stop_area_id,
            'name': stop.name,
            'lon': stop.lon,
            'lat': stop.lat,
        },
        **timetable,
    }


def parse_route_schedules(data, date):
    """Each direction of a line: its stops and, per trip, the times of the day.

    A trip belongs to the day it starts: one that ends after midnight is whole,
    and is not among the trips of the next day.
    """
    directions = []
    stop_area_ids = []
    for schedule in data.get('route_schedules', []):
        table = schedule.get('table') or {}
        rows = table.get('rows') or []
        stops = []
        for row in rows:
            stop_point = row.get('stop_point') or {}
            stop_area = (stop_point.get('stop_area') or {}).get('id')
            stops.append(
                {
                    'id': stop_point.get('id'),
                    'name': stop_point.get('name'),
                    'stop_area_id': stop_area,
                }
            )
            if stop_area and stop_area not in stop_area_ids:
                stop_area_ids.append(stop_area)
        trip_count = max(
            [len(table.get('headers') or [])]
            + [len(row.get('date_times') or []) for row in rows]
        )
        headers = table.get('headers') or []
        trips = []
        for index in range(trip_count):
            times = []
            days = []
            on_demand = False
            for row in rows:
                date_times = row.get('date_times') or []
                date_time = date_times[index] if index < len(date_times) else {}
                parsed = parse_date_time(date_time.get('date_time'))
                times.append(parsed[1] if parsed else None)
                if parsed:
                    days.append(parsed[0])
                if ON_DEMAND_STOP_TIME in (
                    date_time.get('additional_informations') or []
                ):
                    on_demand = True
            header = headers[index] if index < len(headers) else {}
            if any(
                info.startswith(ON_DEMAND_TRIP_PREFIX)
                for info in header.get('additional_informations') or []
            ):
                on_demand = True
            if days and min(days) == date:
                trips.append({'times': times, 'on_demand': on_demand})
        info = schedule.get('display_informations') or {}
        directions.append(
            {
                'direction': info.get('direction'),
                'stops': stops,
                'trips': trips,
            }
        )
    return directions, stop_area_ids


def route_schedules(region, line_id, date, days=1, per_schedule=300):
    return get_json(
        f'/coverage/{region}/lines/{quote(line_id, safe="")}/route_schedules',
        {
            'from_datetime': navitia_date(date),
            'duration': 86400 * days,
            'data_freshness': 'base_schedule',
            'items_per_schedule': per_schedule,
        },
    )


def line_timetable(line, date, cached, search_next=False):
    """Return the timetable of a line (network.KnownLine) on a day.

    None if Navitia lost the line. ``search_next``: as for a stop.
    """
    line_id, region = line.navitia_id, line.region
    key = f'{region}|{line_id}|{date}'

    def read(data=None):
        if data is None:
            data = route_schedules(region, line_id, date)
        directions, stop_area_ids = parse_route_schedules(data, date)
        return {
            'date': date.isoformat(),
            'directions': directions,
            'stop_area_ids': stop_area_ids,
            'next_date': None,
        }

    def next_date():
        wide = route_schedules(region, line_id, date, days=SEARCH_DAYS, per_schedule=1)
        return next_route_date(wide, date)

    timetable = timetable_of('line', key, cached, read)
    if timetable is None:
        return None
    if (
        search_next
        and timetable['published']
        and not any(direction['trips'] for direction in timetable['directions'])
    ):
        timetable['next_date'] = cached('line_next', key, next_date)
    return {
        'line': {
            'line_id': line_id,
            'code': line.code or None,
            'name': line.name or None,
            'network': line.network or None,
            'mode': line.mode or None,
        },
        **timetable,
    }


def next_route_date(data, after):
    """First day after `after` with a trip in a wide search of route_schedules."""
    dates = set()
    for schedule in data.get('route_schedules', []):
        for row in (schedule.get('table') or {}).get('rows') or []:
            for date_time in row.get('date_times') or []:
                parsed = parse_date_time(date_time.get('date_time'))
                if parsed and parsed[0] > after:
                    dates.add(parsed[0])
    return min(dates).isoformat() if dates else None
