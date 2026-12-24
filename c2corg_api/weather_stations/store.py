"""Write the stations and their observations, whatever the provider."""

from datetime import UTC, datetime, timedelta
from itertools import batched

from sqlalchemy import func, or_, select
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


def save_observations(session, observations):
    """Add or correct observations of known stations, return how many changed.

    `observations` may be a generator: it is read by batches, never held whole
    (the scheduler has a few hundred MB). The provider is right about its past:
    a time seen again is replaced, not merged. Empty ones are skipped. A time
    in the future raises: it is a wrong time zone, that would shift them all.
    """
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
            row['suspect'] = o.all_suspect() or None
            row['extra'] = o.extra or None
            rows[o.station_id, o.time] = row
        for row in rows.values():
            _keep_latest(latest.setdefault(row['station_id'], {}), row)
        written += _upsert(
            session, WeatherObservation, list(rows.values()), ['station_id', 'time']
        )
    _save_latest(session, latest)
    return written


def _keep_latest(latest, row):
    suspect = row['suspect'] or ()
    for name in VARIABLES:
        value = row[name]
        if value is None or name in suspect:
            continue
        if name not in latest or row['time'] >= latest[name][0]:
            latest[name] = (row['time'], value)


def _save_latest(session, latest):
    if not latest:
        return
    stations = session.scalars(
        select(WeatherStation)
        .where(WeatherStation.id.in_(latest))
        .order_by(WeatherStation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for station in stations:
        merged = dict(station.latest)
        for name, (time, value) in latest[station.id].items():
            known = merged.get(name)
            if known is None or datetime.fromisoformat(known['time']) <= time:
                merged[name] = {
                    'value': value,
                    'time': time.astimezone(UTC).isoformat(),
                }
        station.latest = merged
        if merged:
            station.last_observation = max(
                datetime.fromisoformat(v['time']) for v in merged.values()
            )
    session.flush()


def _upsert(session, model, rows, key, touch=False):
    # an unchanged row is not written: most of a file was read the day before
    statement = insert(model).values(rows)
    names = [name for name in rows[0] if name not in key]
    changes = {name: statement.excluded[name] for name in names}
    changed = or_(
        *(getattr(model, name).is_distinct_from(changes[name]) for name in names)
    )
    if touch:
        changes['updated_at'] = func.clock_timestamp()
    return session.execute(
        statement.on_conflict_do_update(index_elements=key, set_=changes, where=changed)
    ).rowcount


def _now():
    return datetime.now(UTC)
