"""The airspaces of openAIP, harvested weekly by country (c2corg/c2c_ui#5359).

openAIP (www.openaip.net, CC BY-NC 4.0: credit openAIP wherever they are
shown) answers the airspaces of a country through its Core API, page by page,
with the key of an openAIP account (`OPENAIP_API_KEY`, from the environment,
never from the .ini). The country exports of its site are signed links valid
24 hours, of no use to a harvester.

Kept: the types that matter to free flight (controlled, restricted,
dangerous, prohibited, military, transponder or radio mandatory zones, and
the zones of other air activities: gliding, parachuting, winches...) whose
floor is below FL195. Each country is a source: what it no longer lists is
deleted, what did not change is not written.
"""

import json
import logging
import os
import threading
import time
from datetime import UTC, datetime

import requests
from sqlalchemy import text

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy

log = logging.getLogger(__name__)

API_URL = 'https://api.core.openaip.net/api/airspaces'
KEY_HEADER = 'x-openaip-api-key'
USER_AGENT = 'camptocamp.org airspaces (+https://www.camptocamp.org)'
TIMEOUT = (5, 60)
# the whole of the pages of a country: TIMEOUT only bounds each read, so an
# answer trickling in could otherwise hold the tick for many minutes
FETCH_SECONDS = 300

# the Alps and the Pyrenees
COUNTRIES = ('FR', 'CH', 'IT', 'AT', 'ES')

# the most a page can hold; a country has a few hundred to a few thousand
PAGE_LIMIT = 1000
# a guard against an answer that never ends its pages
MAX_PAGES = 30

# openAIP airspace types kept (Core API, airspace-schema.json)
KEPT_TYPES = {
    1: 'restricted',
    2: 'danger',
    3: 'prohibited',
    4: 'CTR',
    5: 'TMZ',
    6: 'RMZ',
    7: 'TMA',
    8: 'TRA',
    9: 'TSA',
    13: 'ATZ',
    14: 'MATZ',
    # gliders in numbers
    21: 'gliding sector',
    25: 'MTA',
    26: 'CTA',
    # parachuting, winch launches, free flight (ENR 5.5): a drop zone is a
    # danger to a paraglider
    28: 'aerial sporting or recreational activity',
    29: 'low altitude overflight restriction',
    # controlled (Switzerland), from below FL195
    34: 'LTA',
    36: 'MCTR',
}

# FL195, in feet: above it, no free flight
MAX_FLOOR_FT = 19500
# openAIP units of a vertical limit
METER, FEET, FLIGHT_LEVEL = 0, 1, 6
FEET_BY_UNIT = {METER: 1 / 0.3048, FEET: 1, FLIGHT_LEVEL: 100}
# the GeoJSON geometries kept (openAIP gives polygons)
POLYGONAL = ('Polygon', 'MultiPolygon')


class OpenAipAirspacesHarvester(Harvester):
    """The airspaces of each country, once a week (source: the country code)."""

    name = 'openaip.airspaces'
    # an airspace changes with the AIRAC cycles (28 days) at most; a failed
    # country is retried by the backoff, up to every 12 hours
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    # a few MB a country: the rows keep what matters
    keep_payloads_days = 0
    # each source reads a few pages: a country a tick is enough
    requests_per_minute = 1

    def sources(self):
        # none without the key of the API: the sources are disabled
        if not os.getenv('OPENAIP_API_KEY'):
            return []
        return list(COUNTRIES)

    def url(self, source):
        return API_URL

    def fetch(self, source, state):
        items = fetch_items(source, os.getenv('OPENAIP_API_KEY'))
        # sorted, so that the same airspaces in another order are the same
        # payload for the runner (which skips an unchanged one)
        items.sort(key=lambda item: str(item.get('_id')))
        content = json.dumps(items, sort_keys=True, separators=(',', ':'))
        return Payload(content.encode(), 'application/json')

    def store(self, session, source, payload):
        try:
            items = json.loads(payload.content)
        except json.JSONDecodeError as e:
            raise ValueError(f'{source}: invalid JSON ({e})') from e
        if not isinstance(items, list) or not items:
            # an empty answer is a failed download: it would delete them all
            raise ValueError(f'{source}: no airspaces')
        rows = [row for row in map(row_of, items) if row is not None]
        if not rows:
            # every country has CTRs: an answer without any airspace kept is
            # broken, and would delete them all too
            raise ValueError(f'{source}: no airspace of a kept type')
        return Stored(published=save(session, source, rows))


def fetch_items(country, key):
    """Return all the airspaces openAIP lists for a country, page by page."""
    deadline = time.monotonic() + FETCH_SECONDS
    items = []
    total = None
    page = 1
    for _ in range(MAX_PAGES):
        data = fetch_page(country, key, page, deadline - time.monotonic())
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise ValueError(f'{country}: page {page} lists no airspaces')
        if total is None:
            total = data.get('totalCount')
        items += data['items']
        next_page = data.get('nextPage')
        if not next_page:
            # what is missing would be deleted: all of them, or none. The
            # distinct ids: a page repeated would hide a missing one
            ids = {str(item.get('_id')) for item in items if isinstance(item, dict)}
            if not isinstance(total, int) or len(ids) < total:
                raise ValueError(f'{country}: {len(ids)} airspaces of {total}')
            return items
        page = next_page
    raise ValueError(f'{country}: more than {MAX_PAGES} pages')


def fetch_page(country, key, page, seconds):
    """Return the JSON of a page of openAIP, read within `seconds`.

    Read by a thread that is given up when the time is out (its answer is
    closed): a per-read timeout does not bound a body sent byte by byte.
    """
    opened = {}
    outcome = {}

    def read():
        try:
            response = requests.get(
                API_URL,
                params={'country': country, 'page': page, 'limit': PAGE_LIMIT},
                headers={KEY_HEADER: key, 'User-Agent': USER_AGENT},
                timeout=TIMEOUT,
                stream=True,
            )
            try:
                opened['response'] = response
                if opened.get('expired'):
                    return
                # an HTTP error (401: a wrong key, 429: the rate limit) is a
                # failed fetch, recorded and retried
                response.raise_for_status()
                outcome['data'] = response.json()
            finally:
                response.close()
        except BaseException as e:
            outcome['error'] = e

    thread = threading.Thread(target=read, daemon=True, name='openaip')
    thread.start()
    thread.join(max(seconds, 0))
    if thread.is_alive():
        opened['expired'] = True
        response = opened.get('response')
        if response is not None:
            response.close()
        raise ValueError(f'{country}: no answer within {FETCH_SECONDS} s')
    if 'error' in outcome:
        raise outcome['error']
    return outcome['data']


def floor_ft(limit):
    """Return a vertical limit in feet, None when unknown (not a number)."""
    if not isinstance(limit, dict):
        return None
    value, unit = limit.get('value'), limit.get('unit')
    if not isinstance(value, int | float) or unit not in FEET_BY_UNIT:
        return None
    return value * FEET_BY_UNIT[unit]


def row_of(item):
    """Return the row of an airspace to keep, else None."""
    if not isinstance(item, dict) or item.get('type') not in KEPT_TYPES:
        return None
    lower = item.get('lowerLimit') or {}
    floor = floor_ft(lower)
    # an unknown floor is kept: better shown than missed
    if floor is not None and floor >= MAX_FLOOR_FT:
        return None
    geometry = item.get('geometry')
    if not item.get('_id') or not isinstance(geometry, dict):
        return None
    # only areas: a line or a point would be stored as nothing
    if geometry.get('type') not in POLYGONAL:
        return None
    upper = item.get('upperLimit') or {}
    return {
        'openaip_id': str(item['_id']),
        'name': str(item.get('name') or '').strip() or str(item['_id']),
        'type': item['type'],
        'icao_class': _int(item.get('icaoClass')),
        'lower_value': _int(lower.get('value')),
        'lower_unit': _int(lower.get('unit')),
        'lower_datum': _int(lower.get('referenceDatum')),
        'upper_value': _int(upper.get('value')),
        'upper_unit': _int(upper.get('unit')),
        'upper_datum': _int(upper.get('referenceDatum')),
        'source_updated_at': _datetime(item.get('updatedAt')),
        'geometry': geometry,
    }


def save(session, country, rows):
    """Write the airspaces of a country that changed, delete the gone ones.

    Return whether anything was written. The geometries are read as GeoJSON
    (WGS84), made valid, kept polygonal and stored in EPSG:3857 (the SRID of
    the documents geometries); one that has no polygon left is skipped.
    """
    # once each: an airspace listed twice would update its row twice
    by_id = {row['openaip_id']: row for row in rows}
    values = {'country': country, 'rows': json.dumps(list(by_id.values()))}
    # no polygon left in any of the answer (what it brings, not what is
    # stored already): a broken answer, which would delete the others
    if not session.execute(_POLYGONS, values).scalar():
        raise ValueError(f'{country}: no airspace with a polygon')
    written = session.execute(_UPSERT, values).all()
    deleted = session.execute(_DELETE, {'country': country, 'ids': list(by_id)}).all()
    log.info(
        'openAIP %s: %d airspaces kept, %d written, %d deleted',
        country,
        len(by_id),
        len(written),
        len(deleted),
    )
    return bool(written or deleted)


# the geometry of a row as stored: valid, polygonal, in EPSG:3857
_GEOM = """
    ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Transform(
        ST_SetSRID(ST_Force2D(
            ST_GeomFromGeoJSON(CAST(r.geometry AS text))), 4326),
        3857)), 3))
"""

# the rows of the answer that keep a polygon once stored
_POLYGONS = text(
    f"""
    SELECT count(*)
    FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(geometry jsonb)
    WHERE NOT ST_IsEmpty({_GEOM})
    """  # nosec B608: a constant of this module, no input
)

_UPSERT = text(
    f"""
    WITH incoming AS (
        SELECT r.openaip_id, r.name, r.type, r.icao_class,
               r.lower_value, r.lower_unit, r.lower_datum,
               r.upper_value, r.upper_unit, r.upper_datum,
               r.source_updated_at,
               {_GEOM} AS geom
        FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(
            openaip_id text, name text, type smallint, icao_class smallint,
            lower_value integer, lower_unit smallint, lower_datum smallint,
            upper_value integer, upper_unit smallint, upper_datum smallint,
            source_updated_at timestamptz, geometry jsonb)
    )
    INSERT INTO guidebook.airspaces AS a
        (country, openaip_id, name, type, icao_class,
         lower_value, lower_unit, lower_datum,
         upper_value, upper_unit, upper_datum,
         geom, source_updated_at, updated_at)
    SELECT :country, openaip_id, name, type, icao_class,
           lower_value, lower_unit, lower_datum,
           upper_value, upper_unit, upper_datum,
           geom, source_updated_at, clock_timestamp()
    FROM incoming
    WHERE NOT ST_IsEmpty(geom)
    ON CONFLICT (country, openaip_id) DO UPDATE SET
        name = EXCLUDED.name,
        type = EXCLUDED.type,
        icao_class = EXCLUDED.icao_class,
        lower_value = EXCLUDED.lower_value,
        lower_unit = EXCLUDED.lower_unit,
        lower_datum = EXCLUDED.lower_datum,
        upper_value = EXCLUDED.upper_value,
        upper_unit = EXCLUDED.upper_unit,
        upper_datum = EXCLUDED.upper_datum,
        geom = EXCLUDED.geom,
        source_updated_at = EXCLUDED.source_updated_at,
        updated_at = EXCLUDED.updated_at
    WHERE (a.name, a.type, a.icao_class,
           a.lower_value, a.lower_unit, a.lower_datum,
           a.upper_value, a.upper_unit, a.upper_datum, a.source_updated_at)
          IS DISTINCT FROM
          (EXCLUDED.name, EXCLUDED.type, EXCLUDED.icao_class,
           EXCLUDED.lower_value, EXCLUDED.lower_unit, EXCLUDED.lower_datum,
           EXCLUDED.upper_value, EXCLUDED.upper_unit, EXCLUDED.upper_datum,
           EXCLUDED.source_updated_at)
       OR a.geom IS DISTINCT FROM EXCLUDED.geom
    RETURNING a.openaip_id
    """  # nosec B608: a constant of this module, no input
)

# the airspaces of the country that its answer no longer lists (or whose
# type or floor is no longer kept)
_DELETE = text(
    """
    DELETE FROM guidebook.airspaces
    WHERE country = :country AND NOT (openaip_id = ANY(CAST(:ids AS text[])))
    RETURNING openaip_id
    """
)


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).isoformat()
