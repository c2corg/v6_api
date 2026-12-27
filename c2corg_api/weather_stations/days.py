"""The summaries of the days of the stations (docs/weather-stations.md, "Days").

Computed the same way for every provider, from observations read from a file
(a harvester) or from the database (c2corg_api.jobs.weather_stations).
"""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from itertools import batched
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select

from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
    WeatherStation,
)
from c2corg_api.weather_stations.model import (
    MANUAL,
    OBSERVATION_COLUMNS,
    VARIABLES,
    Observation,
)
from c2corg_api.weather_stations.store import insert_rows

# the time zone of the days
TZ = ZoneInfo('Europe/Paris')
# how long the observations are kept; the days are kept forever
RETENTION = timedelta(days=30)
# the depth of a day is its reading of the morning
MORNING = time(8)
# m/s: under it, the wind is calm (Beaufort 0)
CALM = 0.3
# degrees of each of the 16 compass sectors
SECTOR = 22.5
# a day of fewer observations does not replace one the archive of the provider
# took over (half a day, every 30 minutes)
PARTIAL = 24
BATCH = 500
# a row with none of these has no reading: the checked depth of the morning
# alone, or fields of `extra`
READINGS = tuple(name for name in VARIABLES if name != 'snow_depth_checked')

ONE_DAY = timedelta(days=1)


def now():
    return datetime.now(UTC)


def day_of(moment):
    return moment.astimezone(TZ).date()


def start_of(day):
    """Return the midnight starting a day, in UTC."""
    return datetime.combine(day, time(), TZ).astimezone(UTC)


def retention_start(now, retention=None):
    """Return the time before which observations are not kept (a midnight)."""
    return start_of(day_of(now) - (retention or RETENTION))


def summarize(observations, manual=()):
    """Yield the summaries of the days of observations (see Summarizer)."""
    summarizer = Summarizer(manual)
    for o in observations:
        yield from summarizer.add(o)
    yield from summarizer.close()


class Summarizer:
    """Turn observations into the summaries of their days, as dicts of columns.

    The observations are given one by one, ordered by time within a station,
    the rows of a station together: only the days still open are held. A day
    with no row of its own is not given. A day whose rows have no reading (the
    checked depth alone) is not a computed one: no `observations` count and
    `source` 'archive', so that the archive of the provider replaces it.

    What is read at a time (the depth, the temperature, the wind...) counts for
    the day of that time; what is measured over the hour before (the
    precipitation, the extremes, the gust, the new snow) for the day that hour
    is in: at midnight, the day before.

    `manual`: the ids of the stations read by an observer. Without a reading up
    to MORNING, the depth of their day is the first one after: often the only
    one.
    """

    def __init__(self, manual=()):
        self.manual = frozenset(manual)
        self.station = self.previous = None
        self.days = {}

    def add(self, o):
        """Add an observation, return the summaries of the days it ends."""
        done = []
        if o.station_id != self.station:
            done = self.close()
            self.station = o.station_id
        elif o.time < self.previous:
            raise ValueError(f'{self.station}: {o.time} comes after {self.previous}')
        self.previous = o.time
        local = o.time.astimezone(TZ)
        today = local.date()
        hour_day = today - ONE_DAY if local.time() == time() else today
        # nothing later can count for a day before that one
        done += self.close(hour_day)
        suspect = set(o.all_suspect())
        self._day(today).add_reading(o, local, suspect)
        self._day(hour_day).add_hour(o, local, suspect)
        return done

    def close(self, before=date.max):
        """Return the summaries of the days before `before`, and forget them."""
        done = []
        for day in sorted(d for d in self.days if d < before):
            summary = self.days.pop(day)
            if summary.rows:
                done.append(
                    {'station_id': self.station, 'day': day, **summary.columns()}
                )
        return done

    def _day(self, day):
        summary = self.days.get(day)
        if summary is None:
            summary = self.days[day] = _Day(self.station in self.manual)
        return summary


class _Day:
    """What the observations of a day add up to."""

    def __init__(self, manual):
        self.manual = manual
        self.rows = self.observations = 0
        self.morning = self.checked = None
        self.depths = []
        self.temperatures = []
        self.lows = []
        self.highs = []
        self.winds = []
        # the speeds of the wind by the sector it came from, calms aside
        self.sectors = defaultdict(list)
        self.gusts = []
        self.humidities = []
        self.precipitations = []
        self.new_snow = []

    def add_reading(self, o, local, suspect):
        """Add what was read at the time of an observation."""
        self.rows += 1
        if any(getattr(o, name) is not None for name in READINGS):
            self.observations += 1
        value = _values(o, suspect)
        if (depth := value('snow_depth')) is not None:
            self.depths.append(depth)
            if local.time() <= MORNING:
                self.morning = depth
        if (checked := value('snow_depth_checked')) is not None:
            self.checked = checked
        _append(self.temperatures, value('temperature'))
        speed, direction = value('wind_speed'), value('wind_direction')
        _append(self.winds, speed)
        if speed is not None and speed >= CALM and direction is not None:
            self.sectors[int((direction + SECTOR / 2) // SECTOR) % 16].append(speed)
        _append(self.humidities, value('humidity'))
        # without the extremes of the hour (ARPA), the readings give them
        if value('temperature_min') is None:
            _append(self.lows, value('temperature'))
        if value('temperature_max') is None:
            _append(self.highs, value('temperature'))

    def add_hour(self, o, local, suspect):
        """Add what was measured over the hour before an observation."""
        value = _values(o, suspect)
        _append(self.lows, value('temperature_min'))
        _append(self.highs, value('temperature_max'))
        _append(self.gusts, value('wind_gust'))
        # rows less than an hour apart overlap: those on the hour only
        if local.minute == local.second == 0:
            _append(self.precipitations, value('precipitation_1h'))
        if (new_snow := value('new_snow')) is not None and o.new_snow_hours:
            self.new_snow.append((o.time, o.new_snow_hours, new_snow))

    def columns(self):
        direction, share = _main_direction(self.sectors, len(self.winds))
        calms = sum(speed < CALM for speed in self.winds)
        morning = self.morning
        if morning is None and self.manual and self.depths:
            morning = self.depths[0]
        return {
            'source': 'observations' if self.observations else 'archive',
            'observations': self.observations or None,
            'snow_depth': self.checked if self.checked is not None else morning,
            'snow_depth_min': min(self.depths, default=None),
            'snow_depth_max': max(self.depths, default=None),
            'new_snow_24h': _new_snow_24h(self.new_snow),
            'temperature_min': min(self.lows, default=None),
            'temperature_max': max(self.highs, default=None),
            'temperature_mean': _mean(self.temperatures),
            'wind_speed_mean': _mean(self.winds),
            'wind_speed_max': max(self.winds, default=None),
            'wind_gust_max': max(self.gusts, default=None),
            'wind_direction_main': direction,
            'wind_direction_main_share': share,
            'wind_calm_share': _percent(calms, len(self.winds)),
            'humidity_mean': _mean(self.humidities),
            'precipitation': (
                round(sum(self.precipitations), 2) if self.precipitations else None
            ),
        }


def _values(observation, suspect):
    return lambda name: None if name in suspect else getattr(observation, name)


def _append(values, value):
    if value is not None:
        values.append(value)


def _mean(values):
    return round(sum(values) / len(values), 2) if values else None


def _percent(count, total):
    return round(100 * count / total, 1) if total else None


def _main_direction(sectors, readings):
    """Return the sector with the most readings, and its share of them.

    On a tie, the windier one. (None, None) without a direction: a mean of the
    degrees would mean nothing for two opposite winds (a valley, day and night).
    """
    if not sectors:
        return None, None
    sector = max(sectors, key=lambda s: (len(sectors[s]), sum(sectors[s]), -s))
    return sector * SECTOR, _percent(len(sectors[sector]), readings)


def _new_snow_24h(measures):
    """Return the sum of measures that cover 24 hours without overlap, or None."""
    total = hours = 0
    covered = None
    for end, duration, value in sorted(measures):
        if covered is not None and end - timedelta(hours=duration) < covered:
            continue
        covered = end
        hours += duration
        total += value
    return round(total, 2) if hours == 24 else None


def save_days(session, rows):
    """Add or update summaries of observations, return how many changed.

    They replace the days of an archive, keeping its new snow when they have
    none. One without any reading is only added, never written over what there
    is; a partial one (PARTIAL) never over a day the archive took over.
    """
    day = WeatherObservationDay
    written = 0
    for batch in batched(rows, BATCH, strict=False):
        statement = insert_rows(day, list(batch))
        new = statement.excluded
        changes = {
            name: new[name] for name in batch[0] if name not in ('station_id', 'day')
        }
        if 'new_snow_24h' in changes:
            changes['new_snow_24h'] = func.coalesce(new.new_snow_24h, day.new_snow_24h)
        changed = or_(
            *(
                getattr(day, name).is_distinct_from(value)
                for name, value in changes.items()
            )
        )
        written += session.execute(
            statement.on_conflict_do_update(
                index_elements=['station_id', 'day'],
                set_=changes,
                where=and_(
                    new.source == 'observations',
                    # archive with a count: a partial day the archive took over
                    or_(
                        day.source != 'archive',
                        day.observations.is_(None),
                        new.observations >= PARTIAL,
                    ),
                    changed,
                ),
            )
        ).rowcount
    return written


def refresh(session, station_id, first, last, only=None):
    """Compute again the days `first` to `last` of a station from the database.

    `only`: among them, the days to write. Return how many changed.
    """
    columns = [
        getattr(WeatherObservation, name)
        for name in OBSERVATION_COLUMNS
        if name != 'extra'
    ]
    # up to the midnight after: it ends the last hour of the last day
    query = (
        select(*columns)
        .where(
            WeatherObservation.station_id == station_id,
            WeatherObservation.time >= start_of(first),
            WeatherObservation.time <= start_of(last + ONE_DAY),
        )
        .order_by(WeatherObservation.time)
    )
    observations = (
        Observation(**{**row._asdict(), 'suspect': frozenset(row.suspect or ())})
        for row in session.execute(query)
    )
    kind = session.scalar(
        select(WeatherStation.kind).where(WeatherStation.id == station_id)
    )
    manual = [station_id] if kind == MANUAL else []
    rows = [
        row
        for row in summarize(observations, manual)
        if first <= row['day'] <= last and (only is None or row['day'] in only)
    ]
    return save_days(session, rows)
