"""The daily snow archive of ARPA Piemonte, into `weather_observation_days`.

One-off backfill (docs/weather-stations.md, "ARPA archive"): the validated
snow depth and new snow of each day, back to the 1980s, of the Piemonte
stations harvested, from the documented API `meteoidro`. The rows have
`source = 'archive'` and never replace one computed from observations.
"""

import time
from datetime import date
from itertools import batched

import requests
from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.models.weather_station import WeatherObservationDay, WeatherStation
from c2corg_api.weather_stations.arpa_piemonte import PROVIDER, TIMEOUT, USER_AGENT
from c2corg_api.weather_stations.model import PLAUSIBLE

API_URL = 'https://utility.arpa.piemonte.it/meteoidro/'
BATCH = 1000
# seconds between two requests: be gentle
PAUSE = 2
# a station of the archive with the same code is the same one when this close
NEAR_METRES = 200
NEAR_ELEVATION = 30

# the fields of the archive: their column, the range of model.PLAUSIBLE
COLUMN_OF = {
    'hs': ('snow_depth', 'snow_depth'),
    'hn': ('new_snow_24h', 'new_snow'),
    'tmin': ('temperature_min', 'temperature_min'),
    'tmax': ('temperature_max', 'temperature_max'),
}


def get_json(url, params=None):
    response = requests.get(
        url, params=params, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def pages(path, params=None, pause=PAUSE):
    """Yield the results of a list of the API, page by page."""
    url = API_URL + path
    while url:
        data = get_json(url, params)
        yield from data['results']
        # the link of the next page holds the parameters
        url, params = data['next'], None
        if url:
            url = url.replace('http://', 'https://', 1)
            time.sleep(pause)


def stations_of(session):
    """Return the Piemonte stations stored: (station, lon, lat)."""
    point = func.ST_Transform(WeatherStation.geom, 4326)
    query = (
        select(WeatherStation, func.ST_X(point), func.ST_Y(point))
        .where(WeatherStation.provider == PROVIDER, WeatherStation.network == 'PIE')
        .order_by(WeatherStation.id)
    )
    return session.execute(query).all()


def point_of(station, lon, lat, archive):
    """Return the measuring point of the archive of a station, else None.

    `archive`: the stations of the archive (`stazione_nivologica`). Their
    `codice_stazione` is the code of the live feed (`PIE_004`: `004`); the
    place is checked too.
    """
    code = station.code.partition('_')[2]
    points = {
        entry['fk_id_punto_misura_nivo'].rstrip('/').rsplit('/', 1)[1]
        for entry in archive
        if entry['codice_stazione'] == code
        and _metres(lon, lat, entry) <= NEAR_METRES
        and station.elevation is not None
        and abs(entry['quota_stazione'] - station.elevation) <= NEAR_ELEVATION
    }
    return points.pop() if len(points) == 1 else None


def _metres(lon, lat, entry):
    # good enough over a few hundred metres at this latitude
    dx = (entry['longitudine_e_wgs84_d'] - lon) * 78_000
    dy = (entry['latitudine_n_wgs84_d'] - lat) * 111_000
    return (dx**2 + dy**2) ** 0.5


def day_of(station_id, record):
    """Return the row of a day of the archive, None without any value."""
    row = {
        'station_id': station_id,
        'day': date.fromisoformat(record['data']),
        'source': 'archive',
    }
    doubtful = {}
    for field, (column, variable) in COLUMN_OF.items():
        value = record.get(field)
        low, high = PLAUSIBLE[variable]
        row[column] = None
        if value is None:
            continue
        # the days have no `suspect`: an impossible value is kept aside
        if low <= value <= high:
            row[column] = value
        else:
            doubtful[field] = value
    if not doubtful and all(row[column] is None for column, _ in COLUMN_OF.values()):
        return None
    row['extra'] = doubtful or None
    return row


def save_days(session, rows):
    """Add or correct days of the archive, return how many changed.

    A day computed from observations is not replaced: only its new snow is
    filled, when it has none.
    """
    day = WeatherObservationDay
    written = 0
    for batch in batched(rows, BATCH, strict=False):
        statement = insert(day).values(list(batch))
        new = statement.excluded
        archived = day.source == 'archive'
        changes = {
            name: case((archived, new[name]), else_=getattr(day, name))
            for name in batch[0]
            if name not in ('station_id', 'day', 'source')
        }
        changes['new_snow_24h'] = case(
            (archived, new.new_snow_24h),
            else_=func.coalesce(day.new_snow_24h, new.new_snow_24h),
        )
        changed = or_(
            *(
                getattr(day, name).is_distinct_from(value)
                for name, value in changes.items()
            )
        )
        written += session.execute(
            statement.on_conflict_do_update(
                index_elements=['station_id', 'day'], set_=changes, where=changed
            )
        ).rowcount
    return written


def backfill(session, since=None, codes=None, progress=print, pause=PAUSE):
    """Backfill the days of the Piemonte stations, a transaction by station.

    `since`: the first day; `codes`: only these stations (`PIE_004`). A station
    whose request fails is left for another run. Return the number of stations
    done, without a match and failed, and of days written.
    """
    archive = list(pages('stazione_nivologica/', pause=pause))
    count = {'stations': 0, 'unmatched': 0, 'failed': 0, 'days': 0}
    for station, lon, lat in stations_of(session):
        if codes and station.code not in codes:
            continue
        point = point_of(station, lon, lat, archive)
        if point is None:
            count['unmatched'] += 1
            progress(f'{station.code}: not in the archive')
            continue
        params = {'fk_id_punto_misura_nivo': point}
        if since:
            params['data_min'] = since.isoformat()
        time.sleep(pause)
        # once each: a day given twice would update its row twice
        try:
            rows = {
                row['day']: row
                for record in pages('dati_giornalieri_nivo/', params, pause)
                if (row := day_of(station.id, record)) is not None
            }
        except requests.RequestException as e:
            count['failed'] += 1
            progress(f'{station.code}: {e!r}')
            continue
        written = save_days(session, rows.values())
        session.commit()
        count['stations'] += 1
        count['days'] += written
        progress(f'{station.code} ({point}): {len(rows)} days, {written} written')
    return count
