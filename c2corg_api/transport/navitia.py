"""Planned timetables of the public transport, read from Navitia.

Navitia is paid per request, so everything here is meant to be cached by the
caller: the functions take a ``cached(kind, key, creator)`` callable, and make
one request per creator. The map gives the Navitia id of a line or a stop
(transport_tiles/match.py), checked by the caller (network.py): a timetable is
one request. The requests count in the daily budget of the API (see
views/navitia.py), and in a lower one of the timetables (``budget``).

Only the planned timetables are asked for (``data_freshness=base_schedule``):
real time is not needed to know whether a line runs. They are asked a week at a
time, and given as the operators print them: each trip once, with the days of
the week it runs.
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

WEEK_DAYS = 7
SEARCH_DAYS = 30
# the trips of a direction, or the departures of a line at a stop, in one answer:
# 100 a day over a week. Beyond, the answer stops at an earlier day
MAX_ITEMS = 700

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


class Week:
    """The days of a timetable: seven, so each day of the week once.

    The week of ``date`` from its Monday, or from today: Navitia may not have
    the days gone any more. ``monday`` is what the timetable is kept under, so
    that a line or a stop is asked for once a week.
    """

    def __init__(self, date):
        date = max(date, paris_today())
        self.monday = date - datetime.timedelta(days=date.weekday())
        self.first = max(self.monday, paris_today())
        self.last = self.first + datetime.timedelta(days=WEEK_DAYS - 1)


def last_whole_day(week, schedules):
    """Return the last day that all the schedules have whole.

    ``schedules``: the dates of the items of each of them. One that has as many
    items as asked for was cut, somewhere in its last day.
    """
    last = week.last
    for dates in schedules:
        if len(dates) >= MAX_ITEMS:
            last = min(last, max(dates) - datetime.timedelta(days=1))
    return max(last, week.first)


def weekdays(dates):
    """Return the days of the week of dates: 1 for Monday, 7 for Sunday."""
    return sorted({date.isoweekday() for date in dates})


def stop_schedules(region, stop_area_id, date, days=1, per_schedule=MAX_ITEMS):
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


def parse_stop_schedules(data, week):
    """Read the lines of a stop: their departures, and the days of each.

    Also returns the last day they are known for.
    """
    schedules = []
    for schedule in data.get('stop_schedules', []):
        departures = []
        for date_time in schedule.get('date_times', []):
            parsed = parse_date_time(date_time.get('date_time'))
            if parsed:
                on_demand = ON_DEMAND_STOP_TIME in (
                    date_time.get('additional_informations') or []
                )
                departures.append((*parsed, on_demand))
        schedules.append((schedule, departures))
    last = last_whole_day(
        week, [[date for date, _, _ in departures] for _, departures in schedules]
    )

    lines = []
    for schedule, departures in schedules:
        info = schedule.get('display_informations') or {}
        route = schedule.get('route') or {}
        line = route.get('line') or {}
        dates = {}
        for date, time, on_demand in departures:
            if week.first <= date <= last:
                dates.setdefault((time, on_demand), []).append(date)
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
                'departures': [
                    {'time': time, 'days': weekdays(days), 'on_demand': on_demand}
                    for (time, on_demand), days in sorted(dates.items())
                ],
            }
        )
    lines.sort(key=lambda line: (not line['departures'], line['code'] or ''))
    return lines, last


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

    None when Navitia does not have the line or the stop any more. A week that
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
    """Return the departures of a stop (network.KnownStop) in the week of a day.

    None if Navitia lost the stop. ``search_next``: when nothing runs that week,
    search the next day of service (one more request).
    """
    stop_area_id = stop.navitia_id
    region = stop.region or region_of(stop.lon, stop.lat, cached)
    week = Week(date)
    key = f'{region}|{stop_area_id}|{week.monday}'

    def read(data=None):
        if data is None:
            data = stop_schedules(region, stop_area_id, week.first, days=WEEK_DAYS)
        lines, last = parse_stop_schedules(data, week)
        return {
            'first_day': week.first.isoformat(),
            'last_day': last.isoformat(),
            'lines': lines,
            'next_date': None,
        }

    timetable = timetable_of('stop', key, cached, read)
    if timetable is None:
        return None
    if (
        search_next
        and timetable['published']
        and not any(line['departures'] for line in timetable['lines'])
    ):
        after = datetime.date.fromisoformat(timetable['last_day'])

        def next_date():
            wide = stop_schedules(
                region, stop_area_id, after, days=SEARCH_DAYS, per_schedule=1
            )
            return next_running_date(wide, after)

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


def read_trips(table):
    """Read the trips of a table of route_schedules: (day, times, on demand)."""
    rows = table.get('rows') or []
    headers = table.get('headers') or []
    trip_count = max(
        [len(headers)] + [len(row.get('date_times') or []) for row in rows]
    )
    trips = []
    for index in range(trip_count):
        header = headers[index] if index < len(headers) else {}
        on_demand = any(
            info.startswith(ON_DEMAND_TRIP_PREFIX)
            for info in header.get('additional_informations') or []
        )
        times = []
        days = []
        for row in rows:
            date_times = row.get('date_times') or []
            date_time = date_times[index] if index < len(date_times) else {}
            parsed = parse_date_time(date_time.get('date_time'))
            times.append(parsed[1] if parsed else None)
            if parsed:
                days.append(parsed[0])
            if ON_DEMAND_STOP_TIME in (date_time.get('additional_informations') or []):
                on_demand = True
        if days:
            # a trip belongs to the day it starts: one that ends after midnight
            # is whole, and is not among the trips of the next day
            trips.append((min(days), tuple(times), on_demand))
    return trips


def parse_route_schedules(data, week):
    """Read each direction of a line: its stops, its trips and the days of each.

    Also returns the stop areas, and the last day the trips are known for.
    """
    tables = [
        (schedule, read_trips(schedule.get('table') or {}))
        for schedule in data.get('route_schedules', [])
    ]
    last = last_whole_day(week, [[date for date, _, _ in trips] for _, trips in tables])

    directions = []
    stop_area_ids = []
    for schedule, trips in tables:
        stops = []
        for row in (schedule.get('table') or {}).get('rows') or []:
            stop_point = row.get('stop_point') or {}
            stop_area = (stop_point.get('stop_area') or {}).get('id')
            stops.append(
                {
                    'id': stop_point.get('id'),
                    'name': stop_point.get('name'),
                    'label': stop_point.get('label'),
                    'stop_area_id': stop_area,
                }
            )
            if stop_area and stop_area not in stop_area_ids:
                stop_area_ids.append(stop_area)
        dates = {}
        for date, times, on_demand in trips:
            if week.first <= date <= last:
                dates.setdefault((times, on_demand), []).append(date)
        info = schedule.get('display_informations') or {}
        directions.append(
            {
                'direction': info.get('direction'),
                'stops': stops,
                'trips': [
                    {
                        'times': list(times),
                        'days': weekdays(days),
                        'on_demand': on_demand,
                    }
                    for (times, on_demand), days in sorted(
                        dates.items(),
                        # by the time they start
                        key=lambda trip: next(time for time in trip[0][0] if time),
                    )
                ],
            }
        )
    return directions, stop_area_ids, last


def route_schedules(region, line_id, date, days=1, per_schedule=MAX_ITEMS):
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
    """Return the timetable of a line (network.KnownLine) in the week of a day.

    None if Navitia lost the line. ``search_next``: as for a stop.
    """
    line_id, region = line.navitia_id, line.region
    week = Week(date)
    key = f'{region}|{line_id}|{week.monday}'

    def read(data=None):
        if data is None:
            data = route_schedules(region, line_id, week.first, days=WEEK_DAYS)
        directions, stop_area_ids, last = parse_route_schedules(data, week)
        return {
            'first_day': week.first.isoformat(),
            'last_day': last.isoformat(),
            'directions': directions,
            'stop_area_ids': stop_area_ids,
            'next_date': None,
        }

    timetable = timetable_of('line', key, cached, read)
    if timetable is None:
        return None
    if (
        search_next
        and timetable['published']
        and not any(direction['trips'] for direction in timetable['directions'])
    ):
        after = datetime.date.fromisoformat(timetable['last_day'])

        def next_date():
            wide = route_schedules(
                region, line_id, after, days=SEARCH_DAYS, per_schedule=1
            )
            return next_route_date(wide, after)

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
