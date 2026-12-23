"""The snow of the regions, as figures, taken from their bulletins."""
# Two groups by region and day, each written on its own: the new snow, and the
# depth with the limits of the snow cover. From customData.MeteoFrance
# (Météo-France, both) and the weather of SLF (the new snow only; see
# weather.py). A missing figure is null or left out, never 0; a negative one
# is a missing one.

from datetime import date, datetime

from sqlalchemy import and_, case, func, or_, tuple_
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.avalanche_bulletins.region_ids import region_keys
from c2corg_api.models.avalanche_bulletin import AvalancheRegionSnow

NEW_SNOW = ('new_snow', 'new_snow_forecast')
COVER = ('depth', 'limit_north', 'limit_south')


def from_meteofrance(meteofrance, publication_time):
    """Return the new snow and the snow cover of a BRA, by day.

    `meteofrance`: its `customData.MeteoFrance`. Its `history` gives the past
    days, its `newSnow` and `snowCover` the last ones, and the new snow of the
    days to come.
    """
    meteofrance = meteofrance or {}
    history = meteofrance.get('history') or {}
    published = publication_time.astimezone(CET).date()
    # observed up to the day of publication, but not beyond the last day of
    # the history: a bulletin amended the next morning still only forecasts
    # that day
    reported = _last_day(history.get('newSnow'))
    observed = min(published, reported) if reported else published
    new = {}
    for block in (history.get('newSnow'), meteofrance.get('newSnow')):
        block = block or {}
        for values in block.get('days') or []:
            entry = _new_entry(
                block.get('elevation'), values.get('min'), values.get('max')
            )
            if entry and values.get('date'):
                day = date.fromisoformat(values['date'])
                new[day] = {'new_snow': [entry], 'new_snow_forecast': day > observed}
    cover = {}
    for values in [*(history.get('snowCover') or []), meteofrance.get('snowCover')]:
        if not values or not values.get('date'):
            continue
        day = date.fromisoformat(values['date'])
        group = _cover(values)
        # no forecast of the snow cover
        if group and day <= published:
            cover[day] = group
    return new, cover


def from_weather(weather, publication_time):
    """Return the new snow of the weather of SLF, by day (no snow cover).

    `weather`: `customData.CH.weather`, its periods of 24 h.
    """
    new = {}
    for period in weather or []:
        end = datetime.fromisoformat(period['period']['end'])
        day, group = from_period(end, period.get('newSnow'), end > publication_time)
        # two periods ending the same day: the observed one
        if group and (day not in new or not group['new_snow_forecast']):
            new[day] = group
    return new


def from_period(end, new_snow, forecast):
    """Return the day of a period of SLF and its new snow (None without)."""
    entries = []
    for values in new_snow or []:
        amount = values.get('snowCm')
        entry = _new_entry(values.get('elevationM'), amount, amount)
        if entry:
            entries.append(entry)
    day = end.astimezone(CET).date()
    if not entries:
        return day, None
    entries.sort(key=lambda entry: entry['elevation'])
    return day, {'new_snow': entries, 'new_snow_forecast': forecast}


def save(session, region_ids, publication_time, new, cover):
    """Store the groups of figures of regions, by day.

    Within a group, an observed new snow replaces a forecast one and a
    forecast never replaces an observed one; between two of the same kind,
    and for the snow cover, the latest publication wins (a correction at the
    same time too). A group a publication does not have is left as it is, so
    the order of the writes does not matter (backfill).
    """
    table = AvalancheRegionSnow
    for days, names, published in (
        (new, NEW_SNOW, 'new_snow_publication_time'),
        (cover, COVER, 'cover_publication_time'),
    ):
        if not days:
            continue
        # in the order of the key: concurrent writers do not deadlock
        rows = [
            {
                'region_id': region_id,
                'day': day,
                'region_keys': region_keys(region_id),
                **days[day],
                published: publication_time,
                'updated_at': func.clock_timestamp(),
            }
            for region_id in sorted(region_ids)
            for day in sorted(days)
        ]
        insertion = insert(table).values(rows)
        excluded = insertion.excluded
        stored = getattr(table, published)
        values = tuple_(*(getattr(table, name) for name in names))
        different = values.is_distinct_from(tuple_(*(excluded[n] for n in names)))
        # the same figures published later only move the publication time
        newer = and_(
            stored <= excluded[published], or_(different, stored < excluded[published])
        )
        if names == NEW_SNOW:
            newer = or_(
                # observed over forecast, whenever published
                and_(table.new_snow_forecast, ~excluded.new_snow_forecast),
                and_(table.new_snow_forecast == excluded.new_snow_forecast, newer),
            )
        session.execute(
            insertion.on_conflict_do_update(
                index_elements=['region_id', 'day'],
                set_={
                    **{name: excluded[name] for name in (*names, published)},
                    # only a change of the figures changes the cache
                    'updated_at': case(
                        (different, excluded.updated_at), else_=table.updated_at
                    ),
                },
                where=or_(stored.is_(None), newer),
            )
        )


def _last_day(block):
    days = [d['date'] for d in (block or {}).get('days') or [] if d.get('date')]
    return date.fromisoformat(max(days)) if days else None


def _new_entry(elevation, lowest, highest):
    elevation, lowest, highest = map(_figure, (elevation, lowest, highest))
    if None in (elevation, lowest, highest):
        return None
    return {'elevation': elevation, 'min': lowest, 'max': highest}


def _cover(values):
    levels = []
    for level in values.get('levels') or []:
        elevation, north, south = (
            _figure(level.get(name)) for name in ('elevation', 'north', 'south')
        )
        if elevation is not None and (north is not None or south is not None):
            levels.append({'elevation': elevation, 'north': north, 'south': south})
    # a limit of 0 of Météo-France is no snow cover, not snow down to 0 m
    north, south = (
        _figure(values.get(name)) or None for name in ('limitNorth', 'limitSouth')
    )
    if not levels and north is None and south is None:
        return None
    levels.sort(key=lambda level: level['elevation'])
    return {'depth': levels, 'limit_north': north, 'limit_south': south}


def _figure(value):
    # whole centimetres and meters
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return round(value)
