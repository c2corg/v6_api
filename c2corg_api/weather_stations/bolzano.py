"""The stations of the Province of Bolzano, South Tyrol (CC0).

The web service of its weather open data gives the latest values of all its
stations, in the valleys (`categoryId=1`) and in the mountains (3), no key.
Mapping, units and times: docs/weather-stations.md, "Bolzano".

`weather.bolzano` (one source, both files): every hour, one row by station at
the time the feed gives. No history.
"""

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from c2corg_api.harvest.harvester import Harvester, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.weather_stations import feeds, store
from c2corg_api.weather_stations.model import Observation, Station

PROVIDER = 'bolzano'
ATTRIBUTION = 'Provincia autonoma di Bolzano - Alto Adige'
LICENSE = 'CC0 1.0'
STATIONS_URL = (
    'https://api-weather.services.siag.it/api/v2/station'
    '?categoryId={category}&lang=de&format=json'
)
# the valley and the mountain stations (2: the rivers, out of scope)
CATEGORIES = {'valley': 1, 'mountain': 3}

# the clock of `lastUpdated`, written without a zone
TZ = ZoneInfo('Europe/Rome')
# written every 10 minutes: in summer, a newest time this old would be that of
# a feed staying at UTC+1
BEHIND_SECONDS = 50 * 60

MISSING = '--'
# source field to column; the speeds in km/h
COLUMNS = {
    'hs': 'snow_depth',
    't': 'temperature',
    'ff': 'wind_speed',
    'wMax': 'wind_gust',
    'rh': 'humidity',
}
SPEEDS = ('wind_speed', 'wind_gust')
DIRECTION = 'dd'
SECTORS = {
    name: 45 * i for i, name in enumerate(('N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'))
}
# the codes of `measurements`
SENSORS = {
    'HS': 'snow_depth',
    'LT': 'temperature',
    'WG': 'wind',
    'WR': 'wind',
    'LF': 'humidity',
    'N': 'precipitation',
}
# the fields of a row which describe the station
STATION_FIELDS = (
    'id',
    'code',
    'name',
    'altitude',
    'latitude',
    'longitude',
    'categoryId',
    'lwdType',
    'vaxcode',
    'visibility',
    'zoomLevel',
    'measurements',
)
TIME_FIELD = 'lastUpdated'
EXPECTED = {*COLUMNS, DIRECTION, TIME_FIELD, 'code', 'name', 'measurements'}


class BolzanoHarvester(Harvester):
    """The latest values of all the stations (one source), every hour."""

    name = 'weather.bolzano'
    policy = Policy(default_every=60)
    keep_payloads_days = 1

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        return ['stations']

    def url(self, source):
        return STATIONS_URL.format(category=CATEGORIES['mountain'])

    def fetch(self, source, state):
        return feeds.combined(
            **{
                name: feeds.get(STATIONS_URL.format(category=category)).content
                for name, category in CATEGORIES.items()
            }
        )

    def store(self, session, source, payload):
        data = json.loads(payload.content)
        rows = [row for name in CATEGORIES for row in _rows(data[name], name)]
        before = feeds.source_state(session, self, source).get('stations', 0)
        feeds.check_list(len(rows), before, self.name)
        now = feeds.now()
        stations, observations = [], {}
        for row in rows:
            # a station without a date has nothing yet
            moment = _time(row.get(TIME_FIELD), now)
            if moment is None:
                continue
            station = station_of(row)
            stations.append(station)
            observations[station.code] = observation_of(station, moment, row)
        check_clock(observations.values(), now)
        selected = feeds.save_selected(session, self.settings, PROVIDER, stations)
        written = feeds.save_latest_values(
            session,
            self.settings,
            [observations[code] for code in selected],
            self.name,
        )
        return Stored(published=bool(written), state={'stations': len(rows)})


def _rows(document, name):
    rows = document.get('rows') if isinstance(document, dict) else None
    if not rows:
        raise ValueError(f'{name}: no rows')
    missing = EXPECTED - {field for row in rows for field in row}
    if missing:
        raise ValueError(f'{name}: no {", ".join(sorted(missing))}')
    return rows


def _time(label, now):
    """Return the UTC time of a label, None without or for one skipped.

    The hour repeated in autumn is the last of the two not after `now`.
    """
    if not label:
        return None
    local = datetime.fromisoformat(label).replace(tzinfo=TZ)
    summer, winter = (local.replace(fold=fold).astimezone(UTC) for fold in (0, 1))
    if summer > winter:
        # in spring, the hour the clock skips
        return None
    return winter if winter <= now + store.FUTURE else summer


def check_clock(observations, now):
    """Raise when the feed shows that its times are not on `TZ`.

    As for ARPA Piemonte: in winter `TZ` and UTC+1 agree; in summer the times of
    the latter would be stored an hour early, unnoticed.
    """
    last = max((o.time for o in observations), default=None)
    if last is None or not last.astimezone(TZ).dst():
        return
    if (now - last).total_seconds() >= BEHIND_SECONDS:
        raise ValueError(
            f'bolzano: the newest time is {now - last} old: the feed is stopped, or '
            f'not on {TZ} (docs/weather-stations.md, "Bolzano")'
        )


def _value(row, name):
    value = row.get(name)
    return None if value in (None, '', MISSING) else value


def _degrees(text):
    return feeds.number(str(text).replace(',', '.'))


def station_of(row):
    measures = [m['code'] for m in row['measurements'] or ()]
    altitude = feeds.number(row.get('altitude'))
    elevation = None if altitude is None else round(altitude)
    extra = {
        name: row[name]
        for name in ('id', 'categoryId', 'lwdType', 'vaxcode')
        + ('visibility', 'zoomLevel')
        if _value(row, name) is not None
    }
    extra['measurements'] = measures
    if altitude != elevation:
        extra['altitude'] = altitude
    return Station(
        provider=PROVIDER,
        code=row['code'],
        name=row['name'].strip() or row['code'],
        country='IT',
        lon=_degrees(row['longitude']),
        lat=_degrees(row['latitude']),
        elevation=elevation,
        sensors=tuple(sorted({SENSORS[c] for c in measures if c in SENSORS})),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra=extra,
    )


def observation_of(station, moment, row):
    """Return the observation of the latest values of a row."""
    values, extra = {}, {}
    for name in row:
        raw = _value(row, name)
        if raw is None or name in STATION_FIELDS or name == TIME_FIELD:
            continue
        column = COLUMNS.get(name)
        number = feeds.number(raw)
        if name == DIRECTION and raw in SECTORS:
            values['wind_direction'] = SECTORS[raw]
        elif column is None or number is None:
            extra[name] = feeds.value(raw) if isinstance(raw, str) else raw
        elif column in SPEEDS:
            values[column] = round(number / 3.6, 2)
        else:
            values[column] = number
    return Observation(station.id, moment, extra=extra or None, **values)
