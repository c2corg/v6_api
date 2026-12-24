"""Write the stations and their observations, whatever the provider."""

from datetime import UTC, datetime, timedelta
from itertools import batched

from sqlalchemy import func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.models.weather_station import WeatherObservation, WeatherStation
from c2corg_api.weather_stations.model import OBSERVATION_COLUMNS, VARIABLES

BATCH = 500
# a clock a little ahead is not an error, a wrong time zone is
FUTURE = timedelta(minutes=10)


def save_stations(session, stations):
    """Add or update the stations; what they last measured is left as it is."""
    # sorted: two sources writing the same stations do not deadlock
    rows = [
        {
            'id': s.id,
            'provider': s.provider,
            'code': s.code,
            'network': s.network,
            'name': s.name,
            'country': s.country,
            'geom': func.ST_Transform(
                func.ST_SetSRID(func.ST_MakePoint(s.lon, s.lat), 4326), 3857
            ),
            'elevation': s.elevation,
            'kind': s.kind,
            'sensors': sorted(s.sensors),
            'metadata_url': s.metadata_url,
            'attribution': s.attribution,
            'license': s.license,
            'extra': s.extra,
        }
        for s in sorted(stations, key=lambda s: s.id)
    ]
    for batch in batched(rows, BATCH, strict=False):
        _upsert(session, WeatherStation, list(batch), ['id'], touch=True)


def save_observations(session, observations, only=None):
    """Add or correct observations of known stations, return how many changed.

    `observations` may be a generator: it is read by batches, never held whole
    (the scheduler has a few hundred MB). The provider is right about its past:
    a time seen again is replaced, not merged. Empty ones are skipped. A time
    in the future raises: it is a wrong time zone, that would shift them all.

    `only`: names of variables, when the observations say nothing about the
    others (a series with its own times): at a time already stored, only those
    are replaced and the rest of the row stays. They carry nothing else.
    """
    if only is not None and not set(only) <= {*VARIABLES, 'new_snow_hours'}:
        raise ValueError(f'not variables: {only}')
    limit = _now() + FUTURE
    latest = {}
    written = 0
    for batch in batched((o for o in observations if not o.empty), BATCH, strict=False):
        # once each: a time given twice would update its row twice
        rows = {}
        for o in batch:
            if o.time > limit:
                raise ValueError(f'{o.station_id}: {o.time} is in the future')
            row = {name: getattr(o, name) for name in OBSERVATION_COLUMNS}
            # in a local zone, the two 02:30 of the night of October are equal
            row['time'] = o.time.astimezone(UTC)
            if only is not None:
                _check_only(o, only)
            row['suspect'] = o.all_suspect() or None
            row['extra'] = o.extra or None
            rows[o.station_id, row['time']] = row
        for row in rows.values():
            _keep_latest(latest.setdefault(row['station_id'], {}), row)
        written += _upsert(
            session,
            WeatherObservation,
            list(rows.values()),
            ['station_id', 'time'],
            only=only,
        )
    _save_latest(session, latest)
    return written


def _check_only(observation, only):
    # what is not in `only` would be lost without a word
    others = [
        name
        for name in (*VARIABLES, 'new_snow_hours', 'extra')
        if name not in only and getattr(observation, name) is not None
    ]
    if others:
        raise ValueError(f'{observation.station_id}: {others} not in {only}')


def _keep_latest(latest, row):
    suspect = row['suspect'] or ()
    for name in VARIABLES:
        value = row[name]
        if value is None or name in suspect:
            continue
        if name not in latest or row['time'] >= latest[name][0]:
            latest[name] = (row['time'], value)
            # a new snow means nothing without the hours it is measured over
            if name == 'new_snow':
                latest['new_snow_hours'] = (row['time'], row['new_snow_hours'])


def _save_latest(session, latest):
    if not latest:
        return
    stations = session.scalars(
        select(WeatherStation)
        .where(WeatherStation.id.in_(latest))
        .order_by(WeatherStation.id)
        # not FOR UPDATE: the observations just inserted hold a key share lock on
        # their station, two writers of a station would wait for each other
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).all()
    for station in stations:
        merged = dict(station.latest)
        for name, (time, value) in latest[station.id].items():
            known = merged.get(name)
            if known is None or datetime.fromisoformat(known['time']) <= time:
                merged[name] = _latest_value(time, value)
        for name in _withdrawn(session, station.id, merged):
            _replace_latest(session, station.id, merged, name)
        station.latest = merged
        station.last_observation = max(
            (datetime.fromisoformat(v['time']) for v in merged.values()), default=None
        )
    session.flush()


def _latest_value(time, value):
    return {'value': value, 'time': time.astimezone(UTC).isoformat()}


def _withdrawn(session, station, latest):
    """Return the variables whose latest value was corrected to none or a doubt."""
    times = {
        name: datetime.fromisoformat(latest[name]['time'])
        for name in VARIABLES
        if name in latest
    }
    rows = session.execute(
        select(
            WeatherObservation.time,
            WeatherObservation.suspect,
            *(getattr(WeatherObservation, name) for name in VARIABLES),
        ).where(
            WeatherObservation.station_id == station,
            WeatherObservation.time.in_(set(times.values())),
        )
    )
    stored = {row.time: row for row in rows}
    # without its row, a value is only older than what is kept: it stays
    return [
        name
        for name, time in times.items()
        if (row := stored.get(time)) is not None
        and (getattr(row, name) is None or name in (row.suspect or ()))
    ]


def _replace_latest(session, station, latest, name):
    """Put the newest value left of a variable in `latest`, or none."""
    column = getattr(WeatherObservation, name)
    suspect = WeatherObservation.suspect
    row = session.execute(
        select(WeatherObservation.time, column, WeatherObservation.new_snow_hours)
        .where(
            WeatherObservation.station_id == station,
            column.is_not(None),
            or_(suspect.is_(None), ~suspect.contains([name])),
        )
        .order_by(WeatherObservation.time.desc())
        .limit(1)
    ).first()
    values = {name: row[1] if row else None}
    if name == 'new_snow':
        values['new_snow_hours'] = row[2] if row else None
    for key, value in values.items():
        if row is None:
            latest.pop(key, None)
        else:
            latest[key] = _latest_value(row[0], value)


def _upsert(session, model, rows, key, touch=False, only=None):
    # an unchanged row is not written: most of a file was read the day before
    statement = insert(model).values(rows)
    names = only or [name for name in rows[0] if name not in key]
    changes = {name: statement.excluded[name] for name in names}
    if only:
        changes['suspect'] = _merged_suspect(statement, only)
    changed = or_(
        *(
            getattr(model, name).is_distinct_from(value)
            for name, value in changes.items()
        )
    )
    if touch:
        changes['updated_at'] = func.clock_timestamp()
    return session.execute(
        statement.on_conflict_do_update(index_elements=key, set_=changes, where=changed)
    ).rowcount


def _merged_suspect(statement, only):
    # the doubts about the other variables stay, those about `only` are new
    kept = WeatherObservation.suspect
    for name in only:
        kept = func.array_remove(kept, name, type_=WeatherObservation.suspect.type)
    merged = func.array_cat(
        kept, statement.excluded.suspect, type_=WeatherObservation.suspect.type
    )
    return func.nullif(merged, literal_column("'{}'::text[]"))


def _now():
    return datetime.now(UTC)
