"""The mountain stations of ARPA Piemonte (docs/weather-stations.md).

Behind its app meteo3r.it, ARPA Piemonte publishes the list of the stations of
three regional networks (Piemonte, Liguria, Aosta Valley) and one JSON file by
station with its last 3.5 days, every 30 minutes. It is not a documented API:
what does not look as expected fails the source, and the stored data stays.

Harvesters switched together with the one of the archive (arpa_piemonte_archive)
by `harvest.weather.arpa_piemonte.enabled`, each with its own schedule:

- `weather.arpa_piemonte.stations`: the list, weekly. The codes of the stations
  kept are the state of its source;
- `weather.arpa_piemonte.observations`: one source by code of that state.
"""

import json
import math
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import requests
from sqlalchemy.orm import Session

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.models import DBSession
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.weather_stations import config, store
from c2corg_api.weather_stations.model import Observation, Station, station_id

PROVIDER = 'arpa_piemonte'
BASE_URL = 'https://staticm3r.arpa.piemonte.it/meteo3r_production/misure/'
LIST_URL = BASE_URL + 'misureAnagrafica.json'
STATION_URL = BASE_URL + 'misure_{code}.json'
# the page of a station in the app
PAGE_URL = 'https://www.meteo3r.it/?codstaz={code}'
USER_AGENT = 'camptocamp.org weather stations (+https://www.camptocamp.org)'
TIMEOUT = (5, 30)

# the clock of `DATA_ORA` (docs/weather-stations.md, "ARPA times")
TZ = ZoneInfo('Europe/Rome')
# in summer, a Piemonte file whose times stop this long before it was written is
# an hour behind: it is written within the half hour of its last time
BEHIND = timedelta(minutes=50)

# the networks harvested: attribution and licence of their owner (docs, "ARPA
# licences"). Remove one to leave it out
NETWORKS = {
    'PIE': ('Arpa Piemonte - www.arpa.piemonte.it', 'CC BY 4.0'),
    'LIG': ('Arpal - Regione Liguria, via Arpa Piemonte', 'CC BY'),
    'VDA': (
        "Centro funzionale - Regione autonoma Valle d'Aosta, via Arpa Piemonte",
        'CC BY 4.0',
    ),
}

# the stations kept: a snow sensor (`N`), from this altitude up or unknown, and
# a rain gauge (`P`), from this altitude up
MIN_ELEVATION = 800
# the list has 129 snow stations: far fewer is a broken list
MIN_SNOW_STATIONS = 60
# the letters of `TIPO`
SENSOR_OF = {
    'N': 'snow_depth',
    'T': 'temperature',
    'V': 'wind',
    'H': 'humidity',
    'P': 'precipitation',
}
# the fields of the list which have a column
STATION_COLUMNS = (
    'IDRETE',
    'CODSTAZ',
    'IDRETE_CODSTAZ',
    'DENOMINAZIONE',
    'LAT',
    'LON',
)

# the series which have a column
COLUMN_OF = {
    'HS': 'snow_depth',
    'T': 'temperature',
    'RH': 'humidity',
    'P_1H': 'precipitation_1h',
    'VV': 'wind_speed',
    'DD': 'wind_direction',
    'VVR': 'wind_gust',
    'DDR': 'wind_gust_direction',
}
# km/h in the feed, m/s in the columns
SPEEDS = ('wind_speed', 'wind_gust')
DIRECTIONS = ('wind_direction', 'wind_gust_direction')
# not series of their own: the times, and the checked depth with its times
NOT_ALIGNED = ('DATA_ORA', 'DATA_ORA_HS_V', 'HS_V')
# the rivers: out of scope
IGNORED = ('I', 'I_STATO')

LIST_SOURCE = 'list'


class ArpaPiemonteStationsHarvester(Harvester):
    """The list of the stations, weekly (one source)."""

    name = 'weather.arpa_piemonte.stations'
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 7

    def sources(self):
        return [LIST_SOURCE]

    def url(self, source):
        return LIST_URL

    def fetch(self, source, state):
        payload = _get(LIST_URL, state)
        # only the stations kept: the runner stores them again when the list
        # or the rules (NETWORKS...) change
        content = json.dumps(
            kept_stations(payload.content),
            sort_keys=True,
            ensure_ascii=False,
            separators=(',', ':'),
        )
        return replace(
            payload, content=content.encode(), content_type='application/json'
        )

    def store(self, session, source, payload):
        stations = [station_of(entry) for entry in json.loads(payload.content)]
        codes = sorted(station.code for station in stations)
        snow = sorted(s.code for s in stations if 'snow_depth' in s.sensors)
        state = session.get(HarvestSource, self.source_id(source)).state or {}
        _check_not_halved(state.get('codes', []), codes)
        # apart: the rain gauges must not make up for the snow stations. A
        # state without `snow` has snow stations only in `codes`
        _check_not_halved(state.get('snow', state.get('codes', [])), snow, 'snow ')
        store.save_stations(session, stations)
        return Stored(state={'codes': codes, 'snow': snow})


class ArpaPiemonteObservationsHarvester(Harvester):
    """The last 3.5 days of each station (source: `PIE_001`), every 2 hours.

    A run missed is caught up by the next one: the window is much longer.
    """

    name = 'weather.arpa_piemonte.observations'
    policy = Policy(default_every=2 * 60)
    keep_payloads_days = 7
    # about 110 stations: a round takes 11 minutes, and leaves the other
    # harvesters their share of each tick
    requests_per_minute = 10

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        # the stations of the last good list; none before its first fetch
        list_id = ArpaPiemonteStationsHarvester().source_id(LIST_SOURCE)
        with Session(DBSession.get_bind()) as session:
            row = session.get(HarvestSource, list_id)
            codes = ((row and row.state) or {}).get('codes', [])
        codes = [code for code in codes if _network(code) in NETWORKS]
        key = 'weather_stations.arpa_piemonte.stations'
        return config.chosen(self.settings, key, codes)

    def url(self, source):
        return STATION_URL.format(code=source)

    def fetch(self, source, state):
        return _get(self.url(source), state)

    def store(self, session, source, payload):
        rows, checked, last = parse_observations(source, payload.content)
        if _network(source) == 'PIE':
            check_clock(source, last, payload.last_modified)
        written = store.save_observations(session, rows)
        written += store.save_observations(
            session, checked, only=('snow_depth_checked',)
        )
        return Stored(published=bool(written))


def _get(url, state):
    """Return the Payload of a URL; raise NotModified, or on an HTTP error."""
    response = requests.get(
        url,
        headers={'User-Agent': USER_AGENT, **state.conditional_headers()},
        timeout=TIMEOUT,
    )
    if response.status_code != 304:
        # also a 404: a listed station without its file is an error
        response.raise_for_status()
    return Payload.of(response)


def _network(code):
    return code.partition('_')[0]


def kept_stations(content):
    """Return the entries of the list to harvest; raise when it looks broken."""
    entries = json.loads(content)
    if not isinstance(entries, list):
        raise ValueError('the station list is not a list')
    snow = [entry for entry in entries if 'N' in entry['TIPO']]
    if len(snow) < MIN_SNOW_STATIONS:
        raise ValueError(f'the station list has {len(snow)} snow stations')
    kept = [entry for entry in entries if entry['IDRETE'] in NETWORKS and _kept(entry)]
    missing = set(NETWORKS) - {entry['IDRETE'] for entry in kept}
    if missing:
        raise ValueError(f'the station list has no station of {sorted(missing)}')
    return sorted(kept, key=lambda entry: entry['IDRETE_CODSTAZ'])


def _kept(entry):
    elevation = _elevation(entry)
    if elevation is None:
        return 'N' in entry['TIPO']
    return elevation >= MIN_ELEVATION and ('N' in entry['TIPO'] or 'P' in entry['TIPO'])


def _elevation(entry):
    # 0 stands for unknown (a buoy is listed at 0, without any place name)
    quota = entry.get('QUOTA')
    return round(float(quota)) if quota not in (None, '') and float(quota) else None


def _check_not_halved(before, after, kind=''):
    # a list cut short would disable the sources of what it no longer has
    counts = Counter(map(_network, after))
    for network, count in Counter(map(_network, before)).items():
        if network in NETWORKS and counts[network] * 2 < count:
            raise ValueError(
                f'the station list has {counts[network]} {kind}stations of {network}, '
                f'{count} before'
            )


def station_of(entry):
    """Return the Station of an entry of the list."""
    code = entry['IDRETE_CODSTAZ']
    attribution, license = NETWORKS[entry['IDRETE']]
    elevation = _elevation(entry)
    extra = {
        name: value
        for name, value in entry.items()
        if name not in STATION_COLUMNS
        and value not in (None, '')
        # the altitude is in its column, unless that rounded it
        and not (name == 'QUOTA' and value == elevation)
    }
    return Station(
        provider=PROVIDER,
        code=code,
        network=entry['IDRETE'],
        name=entry['DENOMINAZIONE'].strip() or code,
        country='IT',
        lon=float(entry['LON']),
        lat=float(entry['LAT']),
        elevation=elevation,
        sensors=tuple(
            sensor for letter, sensor in SENSOR_OF.items() if letter in entry['TIPO']
        ),
        metadata_url=PAGE_URL.format(code=code),
        attribution=attribution,
        license=license,
        extra=extra,
    )


def utc_times(labels):
    """Return the UTC times of local labels (`2026-12-24 20:30`), in order.

    None for a time the clock skips (in spring). The hour it repeats (in
    autumn) is taken as summer time the first time, winter time the second, or
    when the file starts inside it.
    """
    local = [
        datetime.strptime(label, '%Y-%m-%d %H:%M').replace(tzinfo=TZ)
        for label in labels
    ]
    counts = Counter(local)
    seen = set()
    at_start = True
    times = []
    for moment in local:
        summer, winter = (moment.replace(fold=fold).astimezone(UTC) for fold in (0, 1))
        if summer == winter:
            at_start = False
            times.append(summer)
        elif summer > winter:
            times.append(None)
        else:
            later = moment in seen or (at_start and counts[moment] == 1)
            times.append(winter if later else summer)
        seen.add(moment)
    return times


def parse_observations(code, content):
    """Return the observations of the file of a station.

    As (rows, checked, last): the rows of `DATA_ORA`; the checked depths
    (`HS_V`, a daily series going further back) whose time has no row here, to
    be stored without touching the rest; and the last time of the file.
    """
    data = json.loads(content)
    if not isinstance(data, dict) or data.get('IDRETE_CODSTAZ') != code:
        raise ValueError(f'{code}: not the file of this station')
    series = data.get('DATI')
    if not isinstance(series, dict):
        raise ValueError(f'{code}: no DATI')
    if not series:
        return [], [], None
    checked = _checked_depths(code, series)
    times = utc_times(series['DATA_ORA'])
    aligned = {
        name: values
        for name, values in series.items()
        if name not in NOT_ALIGNED and name not in IGNORED
    }
    for name, values in aligned.items():
        if len(values) != len(times):
            raise ValueError(f'{code}: {len(values)} {name} for {len(times)} times')
    station = station_id(PROVIDER, code)
    rows = []
    for i, moment in enumerate(times):
        columns, extra = _record(aligned, i)
        # a row without a value would erase what is stored: nothing to write
        if not columns and not extra:
            continue
        if moment is None:
            raise ValueError(
                f'{code}: {series["DATA_ORA"][i]} does not exist in {TZ}: the feed '
                'is not on this clock (docs/weather-stations.md, "ARPA times")'
            )
        if moment in checked:
            columns['snow_depth_checked'] = checked.pop(moment)
        rows.append(Observation(station, moment, extra=extra or None, **columns))
    alone = [
        Observation(station, moment, snow_depth_checked=value)
        for moment, value in checked.items()
    ]
    last = max((moment for moment in times if moment is not None), default=None)
    return rows, alone, last


def _checked_depths(code, series):
    labels = series.get('DATA_ORA_HS_V') or []
    values = series.get('HS_V') or []
    if len(labels) != len(values):
        raise ValueError(f'{code}: {len(values)} HS_V for {len(labels)} times')
    checked = {}
    for moment, value in zip(utc_times(labels), values, strict=True):
        if _missing(value):
            continue
        if moment is None or not _number(value):
            raise ValueError(f'{code}: unexpected HS_V {value!r}')
        checked[moment] = value
    return checked


def _record(series, i):
    """Return the columns and the `extra` of the row `i` of the series."""
    columns, extra = {}, {}
    for name, values in series.items():
        value = values[i]
        if _missing(value):
            continue
        column = COLUMN_OF.get(name)
        if column is None or not _number(value):
            extra[name] = value
        elif column in SPEEDS:
            columns[column] = round(value / 3.6, 2)
        elif column in DIRECTIONS:
            # whole degrees in the column
            if -360 <= value <= 720:
                columns[column] = round(value)
            if columns.get(column) != value:
                extra[name] = value
        else:
            columns[column] = value
    return columns, extra


def _missing(value):
    # null is no measure, never 0 (the app also expects 'None')
    return value in (None, '', 'None') or (
        isinstance(value, float) and not math.isfinite(value)
    )


def _number(value):
    return isinstance(value, int | float) and not isinstance(value, bool)


def check_clock(code, last, last_modified):
    """Raise when the file shows that its times are not on `TZ`.

    In winter `TZ` and a clock staying at UTC+1 all year agree; in summer the
    times of the latter would be stored an hour early, unnoticed. A Piemonte
    file runs up to the half hour it is written in (`Last-Modified`).
    """
    if last is None or not last_modified or not last.astimezone(TZ).dst():
        return
    gap = parsedate_to_datetime(last_modified) - last
    if gap >= BEHIND:
        raise ValueError(
            f'{code}: written {gap} after its last time: the feed may not follow '
            f'{TZ} (docs/weather-stations.md, "ARPA times")'
        )
