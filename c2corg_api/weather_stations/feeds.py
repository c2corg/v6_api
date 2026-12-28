"""What the harvesters of several open-data providers share.

The requests (bounded in size and time), the stations kept, and the rows of one
an hour made from the readings finer than an hour (docs/weather-stations.md,
"One row an hour").
"""

import json
import logging
import math
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from c2corg_api.harvest.harvester import NotModified, Payload
from c2corg_api.models import DBSession
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.models.weather_station import WeatherStation
from c2corg_api.weather_stations import config, days, store
from c2corg_api.weather_stations.model import PLAUSIBLE, Observation

log = logging.getLogger(__name__)

USER_AGENT = 'camptocamp.org weather stations (+https://www.camptocamp.org)'
TIMEOUT = (5, 30)
# for a whole download: TIMEOUT only bounds each read
FETCH_SECONDS = 120
# the largest file read is a few MB: far more is not the file expected
MAX_BYTES = 16 * 1024 * 1024
# from there up, and every snow station of an unknown elevation
MIN_ELEVATION = 800
# above it, a station with one of these is kept: rain gauges too
KEPT_SENSORS = frozenset({'snow_depth', 'wind', 'precipitation'})
# a station of a feed of many operators with a clock ahead is left out; more of
# them is a wrong time zone, which store.save_observations refuses
MAX_AHEAD = 0.1

HOUR = timedelta(hours=1)
# the columns read at the hour
AT_THE_HOUR = (
    'snow_depth',
    'temperature',
    'wind_speed',
    'wind_direction',
    'humidity',
)


def now():
    return datetime.now(UTC)


def get(url, state=None, headers=None, max_bytes=MAX_BYTES):
    """Return the Payload of a URL; raise NotModified, or on an HTTP error.

    `state`: of the source, for a conditional GET (only for a source of one URL).
    """
    headers = {'User-Agent': USER_AGENT, **(headers or {})}
    if state is not None:
        headers |= state.conditional_headers()
    with requests.get(url, headers=headers, timeout=TIMEOUT, stream=True) as response:
        if response.status_code == 304:
            raise NotModified()
        response.raise_for_status()
        deadline = time.monotonic() + FETCH_SECONDS
        content = bytearray()
        # not iter_content: it waits for a whole chunk, so a server which
        # trickles bytes would keep it past the deadline
        while chunk := response.raw.read1(1 << 16, decode_content=True):
            content += chunk
            if len(content) > max_bytes:
                raise ValueError(f'{url}: more than {max_bytes} bytes')
            if time.monotonic() > deadline:
                raise ValueError(f'{url}: not downloaded within {FETCH_SECONDS} s')
        return Payload(
            bytes(content),
            response.headers.get('Content-Type'),
            response.headers.get('ETag'),
            response.headers.get('Last-Modified'),
        )


def combined(**parts):
    """Return the payload of a source of several JSON files, as one JSON object.

    Without parsing them: the same files give the same bytes, which the runner
    does not store again.
    """
    content = b','.join(
        json.dumps(name).encode() + b':' + part for name, part in parts.items()
    )
    return Payload(b'{' + content + b'}', 'application/json')


def kept(elevation, sensors):
    """Tell whether a station is one to harvest."""
    if elevation is None:
        return 'snow_depth' in sensors
    return elevation >= MIN_ELEVATION and bool(KEPT_SENSORS & set(sensors))


def known_sensors(session, stations):
    """Return the stations with the sensors they were already stored with.

    A feed without a list of sensors shows them by their values: a silent
    sensor is not a removed one.
    """
    stored = dict(
        session.execute(
            select(WeatherStation.id, WeatherStation.sensors).where(
                WeatherStation.id.in_([s.id for s in stations])
            )
        ).all()
    )
    return [
        replace(s, sensors=tuple(sorted({*s.sensors, *stored.get(s.id, ())})))
        for s in stations
    ]


def save_selected(session, settings, provider, stations):
    """Store the stations to keep among these, return them by code.

    Those of `weather_stations.<provider>.stations` only, when set.
    """
    selected = {
        s.code: s
        for s in known_sensors(session, stations)
        if kept(s.elevation, s.sensors)
    }
    codes = config.chosen(settings, f'weather_stations.{provider}.stations', selected)
    selected = {code: selected[code] for code in codes}
    store.save_stations(session, selected.values())
    return selected


def check_list(count, before, what):
    """Raise on a list of stations empty, or half of what it was."""
    if not count:
        raise ValueError(f'{what}: no station')
    if count * 2 < before:
        raise ValueError(f'{what}: {count} stations, {before} before')


def source_state(session, harvester, source):
    """Return the state of a source, as its last store left it."""
    row = session.get(HarvestSource, harvester.source_id(source))
    return (row and row.state) or {}


def listed_codes(harvester, source, key='codes'):
    """Return what a list source left in its state, for `sources()`."""
    with Session(DBSession.get_bind()) as session:
        return source_state(session, harvester, source).get(key, [])


def save_observations(session, settings, observations):
    """Store observations, but not those older than the retention.

    These would be pruned the next night, and stored again by the next harvest.
    """
    start = days.retention_start(now(), config.retention(settings))
    return store.save_observations(
        session, (o for o in observations if o.time >= start)
    )


def on_time(observations, what):
    """Return observations of many stations without the few from the future."""
    limit = now() + store.FUTURE
    ahead = [o for o in observations if o.time > limit]
    if not ahead or len(ahead) > MAX_AHEAD * len(observations):
        # all of them ahead: save_observations raises
        return observations
    log.warning(
        '%s: left out, ahead of the clock: %s',
        what,
        ', '.join(f'{o.station_id} {o.time.isoformat()}' for o in ahead),
    )
    return [o for o in observations if o.time <= limit]


def save_latest_values(session, settings, observations, what):
    """Store the observations of a feed which only gives the latest values.

    One by station, at the time the feed gives. One older than what the station
    has changes nothing (a station stuck, a feed going back).
    """
    observations = on_time(observations, what)
    last = dict(
        session.execute(
            select(WeatherStation.id, WeatherStation.last_observation).where(
                WeatherStation.id.in_([o.station_id for o in observations])
            )
        ).all()
    )
    newer = [
        o
        for o in observations
        if (known := last.get(o.station_id)) is None or o.time >= known
    ]
    return save_observations(session, settings, newer)


def number(value):
    """Return a value as a finite number, None if it is not one."""
    if isinstance(value, bool):
        return None
    try:
        found = float(value)
    except TypeError, ValueError:
        return None
    return found if math.isfinite(found) else None


def value(text):
    """Return a text as a number when it can be written back the same."""
    try:
        integer = int(text)
    except ValueError:
        found = number(text)
        return found if found is not None and repr(found) == text else text
    return integer if str(integer) == text else text


# a request by time window reads back at least WINDOW; after a gap, from OVERLAP
# before the last time got, and never further than OLDEST
WINDOW = timedelta(hours=6)
OVERLAP = timedelta(hours=4)
OLDEST = timedelta(days=3)


def window_start(now, until, overlap=OVERLAP):
    """Return the time from which to ask a provider its data.

    `until`: the last time got by the previous harvest (ISO), None at the first.
    `overlap`: how far behind that time data may still arrive.
    """
    start = now - OLDEST
    if until is not None:
        previous = datetime.fromisoformat(until) - overlap
        start = max(start, min(now - WINDOW, previous))
    return start.replace(minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class Reading:
    """What a station gives at a time, at a cadence finer than an hour.

    `values`: by column, and `precipitation`: the amount over the interval
    ending at `time`.
    """

    time: datetime
    values: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)
    suspect: frozenset = frozenset()


def hourly(station, readings, covered_from, step=None, covered_to=None):
    """Return the observations of the hours of the readings of a station.

    At the hour H: the columns and the `extra` of the reading at H. Over
    (H-1h, H]: the precipitation (the sum, when none of the intervals of `step`
    is missing), the gust and the extremes of the temperature (those of the
    readings, else of their temperatures).

    `covered_from`: the readings hold everything after it. An hour which starts
    before it would be partial, and replace the whole row stored by an earlier
    harvest: it is left out. So is an hour not ended in the readings,
    or ending after `covered_to`: the time up to which every series has come,
    for readings of several files.
    """
    merged = {}
    for reading in readings:
        found = merged.get(reading.time)
        if found is not None:
            reading = Reading(
                reading.time,
                found.values | reading.values,
                found.extra | reading.extra,
                found.suspect | reading.suspect,
            )
        merged[reading.time] = reading
    hours = {}
    for moment in sorted(merged):
        hours.setdefault(_hour_of(moment), []).append(merged[moment])
    end = max(merged, default=None)
    if covered_to is not None and end is not None:
        end = min(end, covered_to)
    return [
        _observation(station, hour, merged, found, step)
        for hour, found in hours.items()
        if hour <= end and hour - HOUR >= covered_from
    ]


def _hour_of(moment):
    """Return the end of the hour a reading is in: (H-1h, H]."""
    start = moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return start if start == moment else start + HOUR


def _observation(station, hour, merged, readings, step):
    values, extra, suspect = {}, {}, set()
    if at := merged.get(hour):
        values = {n: at.values[n] for n in AT_THE_HOUR if n in at.values}
        suspect = set(at.suspect) & set(values)
        extra = dict(at.extra)
    for column, name, pick in (
        ('wind_gust', 'wind_gust', max),
        ('temperature_min', 'temperature', min),
        ('temperature_max', 'temperature', max),
    ):
        # the provider's extremes, else those of the readings
        source = column if any(column in r.values for r in readings) else name
        found = [r for r in readings if source in r.values]
        if not found:
            continue
        # a doubtful value only when there is no other
        trusted = [r for r in found if not _doubtful(r, source)]
        best = pick(reversed(trusted or found), key=lambda r: r.values[source])
        values[column] = best.values[source]
        if not trusted:
            suspect.add(column)
        if column == 'wind_gust' and 'wind_gust_direction' in best.values:
            values['wind_gust_direction'] = best.values['wind_gust_direction']
            if 'wind_gust_direction' in best.suspect:
                suspect.add('wind_gust_direction')
    if step:
        amounts, doubtful = [], False
        for k in range(HOUR // step):
            reading = merged.get(hour - k * step)
            if reading is None or 'precipitation' not in reading.values:
                break
            amounts.append(reading.values['precipitation'])
            doubtful |= 'precipitation' in reading.suspect or amounts[-1] < 0
        else:
            values['precipitation_1h'] = round(sum(amounts), 2)
            if doubtful:
                suspect.add('precipitation_1h')
    return Observation(
        station, hour, suspect=frozenset(suspect), extra=extra or None, **values
    )


def _doubtful(reading, name):
    if name in reading.suspect:
        return True
    low, high = PLAUSIBLE[name]
    return not low <= reading.values[name] <= high
