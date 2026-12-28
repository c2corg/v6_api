"""The EAWS micro-region polygons: harvested, stored, and served (#2684, #2685)."""
# One source per EAWS country file (gitlab.com/eaws/eaws-regions, served at
# regions.avalanches.org, the same `public/micro-regions` files) plus one per
# language of the region names: the harvest framework fetches and stores
# each on its own schedule, so a names file that is not harvested yet (or a
# geometry file harvested after it) never blocks the other (region_id, day)
# rows: the names are merged into whatever rows already exist, and conversely.
#
# The polygons answer "which avalanche region is this route/outing in"
# (#2685, see `regions_for_geometry`) server-side with PostGIS: the maintainer
# decision is that the API serves them (not @eaws/pmtiles, used by the UI for
# the bulletins only).

import json
import logging
from collections import defaultdict
from datetime import date

import requests
import shapely
from shapely.geometry import shape
from shapely.ops import unary_union
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import DBAPIError

from c2corg_api.avalanche_bulletins.cache import TIMEOUT, USER_AGENT
from c2corg_api.avalanche_bulletins.region_ids import region_keys
from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.models.avalanche_region import AvalancheRegion
from c2corg_api.models.common.attributes import default_langs

log = logging.getLogger(__name__)

MICRO_REGIONS_URL = (
    'https://regions.avalanches.org/micro-regions/{id}_micro-regions.geojson.json'
)
NAMES_URL = 'https://regions.avalanches.org/micro-regions_names/{lang}.json'

# every current EAWS country file except IT-MeteoMont (its 43 regions mostly
# overlap AINEVA's: 19 of them by more than half their area, c2corg/v6_api#2684
# item 9): a gap, not a harvested source
COUNTRIES = (
    'AD', 'AT-02', 'AT-03', 'AT-04', 'AT-05', 'AT-06', 'AT-07', 'AT-08',
    'CH', 'CZ', 'DE-BY', 'ES', 'ES-AR', 'ES-CT', 'ES-CT-L', 'FI', 'FR', 'GB',
    'IS', 'IT-21', 'IT-23', 'IT-25', 'IT-25-SO-LI', 'IT-32-BZ', 'IT-32-TN',
    'IT-34', 'IT-36', 'IT-57', 'NO', 'PL', 'PL-12', 'RO', 'SE', 'SI', 'SK',
    'UA',
)  # fmt: skip

# the languages of micro-regions_names that c2c reads too (of its default_langs)
NAME_LANGS = tuple(
    lang for lang in ('ca', 'de', 'en', 'es', 'fr', 'it', 'sl') if lang in default_langs
)

# names wrong upstream (micro-regions_names), replaced in every language; a new
# one needs a migration for the rows already stored (the names files unchanged
# are not stored again)
NAME_OVERRIDES = {'FR-68': 'Luchonnais'}

# the language spoken where a region is, by the start of its id, the first match:
# its name stands for a missing translation. Switzerland has several: none
LOCAL_LANGS = (
    ('AD', 'ca'),
    ('AT', 'de'),
    ('DE-BY', 'de'),
    ('ES-CT', 'ca'),
    ('ES', 'es'),
    ('FR', 'fr'),
    ('IT-32-BZ', 'de'),
    ('IT', 'it'),
    ('SI', 'sl'),
)

# EAWS features without a start_date are valid since always
DEFAULT_START = date(1900, 1, 1)

# ST_CoverageSimplify and its fallback ST_SimplifyPreserveTopology use the
# same tolerance (degrees, the source files are WGS84): roughly 50 m
TOLERANCE_DEGREES = 0.0005

LOCK = 'avalanche.regions'


def region_name(region_id, names, lang):
    """Return the name of a region to show in `lang`.

    Its name in `lang`, unless it has none or only the English one: then the one
    in its local language. Else the English one, else its id.
    """
    names = names or {}
    english = names.get('en')
    if not lang or lang == 'en':
        return english or region_id
    own = names.get(lang)
    if own and own != english:
        return own
    local = next(
        (code for prefix, code in LOCAL_LANGS if _is_in(region_id, prefix)), None
    )
    return names.get(local) or english or own or region_id


def _is_in(region_id, prefix):
    return region_id == prefix or region_id.startswith(f'{prefix}-')


def regions_for_geometry(session, geometry, day):
    """Return the ids of the regions a document geometry intersects on `day`.

    `geometry` is anything PostGIS accepts where a geometry column is
    expected: a geoalchemy2 WKBElement, or a column/subquery expression (e.g.
    `DocumentGeometry.geom_detail`, in EPSG:3857 like `geom`) — the core use
    case of #2685 ("which avalanche region is this route/outing in").
    """
    return session.scalars(
        select(AvalancheRegion.region_id)
        .where(func.ST_Intersects(AvalancheRegion.geom, geometry), *_valid_on(day))
        .order_by(AvalancheRegion.region_id)
    ).all()


def _valid_on(day):
    return (
        AvalancheRegion.start_date <= day,
        or_(AvalancheRegion.end_date.is_(None), AvalancheRegion.end_date > day),
    )


def version(session, day, bbox, simplified):
    """Return what changes with the regions valid on `day` (a box, or all).

    A fingerprint of every selected row and its update stamp, not their latest
    stamp: stamps are taken before the commit, so a transaction committing
    after a later-stamped one would leave a maximum unchanged.
    """
    minx, miny, maxx, maxy = bbox or (None, None, None, None)
    count, fingerprint = session.execute(
        _VERSION_QUERY[simplified],
        {'day': day, 'minx': minx, 'miny': miny, 'maxx': maxx, 'maxy': maxy},
    ).one()
    return f'{count}:{fingerprint}'


def exists(session, region_id, day):
    """Tell whether a region of this id, with its polygon, is valid on `day`."""
    return session.scalar(
        select(
            select(AvalancheRegion.region_id)
            .where(AvalancheRegion.region_id == region_id, *_valid_on(day))
            .exists()
        )
    )


def is_stored(session, region_id):
    """Tell whether a region, retired or not, or one it holds, has a polygon."""
    found = session.scalars(
        select(AvalancheRegion.region_id)
        # the ids it holds start with it (region_keys)
        .where(AvalancheRegion.region_id.startswith(region_id))
        .distinct()
    )
    return any(region_id in region_keys(other) for other in found)


def summaries(session, day, lang):
    """Return the regions valid on `day` without geometry, sorted by id.

    `center`: a point inside the region, `bbox`: its box; WGS84.
    """
    rows = session.execute(_SUMMARIES_QUERY, {'day': day}).mappings()
    return sorted(
        (
            {
                'id': row['region_id'],
                'name': region_name(row['region_id'], row['names'], lang),
                'country': row['country'],
                'center': [round(row['lon'], 4), round(row['lat'], 4)],
                'bbox': [
                    round(row[name], 4) for name in ('west', 'south', 'east', 'north')
                ],
            }
            for row in rows
        ),
        key=lambda region: region['id'],
    )


def feature_collection(session, day, bbox, simplified, lang):
    """Return the regions valid on `day` as a GeoJSON FeatureCollection (WGS84)."""
    minx, miny, maxx, maxy = bbox or (None, None, None, None)
    rows = (
        session.execute(
            _FEATURES_QUERY[simplified],
            {
                'day': day,
                'minx': minx,
                'miny': miny,
                'maxx': maxx,
                'maxy': maxy,
            },
        )
        .mappings()
        .all()
    )
    return {
        'type': 'FeatureCollection',
        'features': [
            {
                'type': 'Feature',
                'id': row['region_id'],
                'geometry': json.loads(row['geojson']),
                'properties': {
                    'id': row['region_id'],
                    'name': region_name(row['region_id'], row['names'], lang),
                    'country': row['country'],
                    # the coverage/provider registry is PR 3b/PR 1 (#2684, #2683)
                    'provider': None,
                    'startDate': row['start_date'].isoformat(),
                    'endDate': row['end_date'].isoformat() if row['end_date'] else None,
                },
            }
            for row in rows
        ],
    }


# one row by id: the latest polygon, if two were ever valid the same day
_SUMMARIES_QUERY = text(
    """
    SELECT region_id, country, names,
           ST_X(point) AS lon, ST_Y(point) AS lat,
           ST_XMin(box) AS west, ST_YMin(box) AS south,
           ST_XMax(box) AS east, ST_YMax(box) AS north
    FROM (
        SELECT DISTINCT ON (region_id) region_id, country,
               names,
               ST_Transform(ST_PointOnSurface(geom), 4326) AS point,
               ST_Transform(ST_Envelope(geom), 4326) AS box
        FROM guidebook.avalanche_regions
        WHERE start_date <= :day AND (end_date IS NULL OR end_date > :day)
        ORDER BY region_id, start_date DESC
    ) regions
    """
)

# the bbox is an optional filter (`:minx IS NULL`: no box, matches all):
# written out once per column, with no SQL built from a variable or f-string
_VERSION_QUERY = {
    False: text(
        """
        SELECT count(*), md5(COALESCE(string_agg(
            region_id || '|' || start_date || '|' || updated_at,
            ',' ORDER BY region_id, start_date), ''))
        FROM guidebook.avalanche_regions
        WHERE start_date <= :day AND (end_date IS NULL OR end_date > :day)
          AND (:minx IS NULL OR geom && ST_Transform(
              ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326), 3857))
        """
    ),
    True: text(
        """
        SELECT count(*), md5(COALESCE(string_agg(
            region_id || '|' || start_date || '|' || updated_at,
            ',' ORDER BY region_id, start_date), ''))
        FROM guidebook.avalanche_regions
        WHERE start_date <= :day AND (end_date IS NULL OR end_date > :day)
          AND (:minx IS NULL OR geom_simplified && ST_Transform(
              ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326), 3857))
        """
    ),
}
_FEATURES_QUERY = {
    False: text(
        """
        SELECT region_id, country, start_date, end_date, names,
               ST_AsGeoJSON(ST_Transform(geom, 4326), 5) AS geojson
        FROM guidebook.avalanche_regions
        WHERE start_date <= :day AND (end_date IS NULL OR end_date > :day)
          AND (:minx IS NULL OR geom && ST_Transform(
              ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326), 3857))
        ORDER BY region_id, start_date
        """
    ),
    True: text(
        """
        SELECT region_id, country, start_date, end_date, names,
               ST_AsGeoJSON(ST_Transform(geom_simplified, 4326), 5) AS geojson
        FROM guidebook.avalanche_regions
        WHERE start_date <= :day AND (end_date IS NULL OR end_date > :day)
          AND (:minx IS NULL OR geom_simplified && ST_Transform(
              ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326), 3857))
        ORDER BY region_id, start_date
        """
    ),
}


class RegionsHarvester(Harvester):
    """The micro-region polygons of each EAWS country file, and their names.

    Weekly (no season, no window): a region is re-cut a few times a year at
    most. `keep_payloads_days = 0`: the files are a few MB, not worth keeping
    (unlike the small bulletins).
    """

    name = 'avalanche.regions'
    # a failed file is retried by the backoff, up to every 12 hours
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 0

    def sources(self):
        return [f'country:{country}' for country in COUNTRIES] + [
            f'names:{lang}' for lang in NAME_LANGS
        ]

    def url(self, source):
        kind, _, key = source.partition(':')
        if kind == 'country':
            return MICRO_REGIONS_URL.format(id=key)
        return NAMES_URL.format(lang=key)

    def fetch(self, source, state):
        response = requests.get(
            self.url(source),
            headers={**state.conditional_headers(), 'User-Agent': USER_AGENT},
            timeout=TIMEOUT,
        )
        # an HTTP error is a failed fetch (recorded, retried), not an empty file
        response.raise_for_status()
        return Payload.of(response)

    def store(self, session, source, payload):
        if not payload.content:
            return Stored()
        kind, _, key = source.partition(':')
        if kind == 'country':
            return _store_country(session, key, payload.content)
        return _store_names(session, key, payload.content)


def _store_country(session, file_id, content):
    try:
        data = json.loads(content)
    except json.JSONDecodeError as e:
        raise ValueError(f'{file_id}: invalid JSON ({e})') from e
    if not isinstance(data, dict) or data.get('type') != 'FeatureCollection':
        raise ValueError(f'{file_id}: not a GeoJSON FeatureCollection')
    groups = _grouped(data.get('features') or [])
    if not groups:
        return Stored()
    _lock_regions(session)
    names = _harvested_names(session)
    rows = [
        {
            'region_id': region_id,
            'start_date': start,
            'end_date': end,
            'country': _country_of(region_id),
            'source': file_id,
            'names': json.dumps(names.get(region_id, {})),
            'wkt': geom.wkt,
        }
        for (region_id, start, end), geom in groups.items()
    ]
    method = _upsert_polygons(session, rows)
    log.info('%s: %d regions stored (%s simplification)', file_id, len(rows), method)
    return Stored(published=True)


def _store_names(session, lang, content):
    try:
        data = json.loads(content)
    except json.JSONDecodeError as e:
        raise ValueError(f'names {lang}: invalid JSON ({e})') from e
    if not isinstance(data, dict) or not data:
        raise ValueError(f'names {lang}: empty or invalid')
    ids = list(data.keys())
    names = [NAME_OVERRIDES.get(i, str(value)) for i, value in data.items()]
    _lock_regions(session)
    session.execute(
        text(
            """
            UPDATE guidebook.avalanche_regions t
            SET names = jsonb_set(
                    COALESCE(t.names, '{}'::jsonb), ARRAY[:lang], to_jsonb(m.name), true
                ),
                updated_at = clock_timestamp()
            FROM unnest(CAST(:ids AS text[]), CAST(:names AS text[]))
                AS m(region_id, name)
            WHERE t.region_id = m.region_id
              AND (t.names ->> :lang) IS DISTINCT FROM m.name
            """
        ),
        {'lang': lang, 'ids': ids, 'names': names},
    )
    # kept in the source state too: the countries harvested later (or whose
    # rows are new) take their names from it, the unchanged names file being
    # skipped by the runner
    return Stored(state={'names': dict(zip(ids, names, strict=True))})


def _lock_regions(session):
    # serializes the stores of names and countries (until commit): each sees
    # what the other committed, so no name is lost between the two
    session.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': LOCK})


def _harvested_names(session):
    """Return the names of the names files harvested so far, by region id."""
    names = defaultdict(dict)
    for source_id, by_region in session.execute(
        text(
            """
            SELECT id, state -> 'names' FROM guidebook.harvest_sources
            WHERE harvester = :harvester AND state -> 'names' IS NOT NULL
            """
        ),
        {'harvester': RegionsHarvester.name},
    ):
        lang = source_id.rpartition(':')[2]
        for region_id, name in by_region.items():
            names[region_id][lang] = NAME_OVERRIDES.get(region_id, name)
    return names


def _grouped(features):
    """Group the features of a file by (id, start, end), unioning duplicates.

    A few ids of some files (9 of IT-25) are split across several features
    of the same validity: unioned here, `ST_Multi` at insertion keeps the
    stored geometry a MultiPolygon even for the (most common) single ones.
    """
    by_key = defaultdict(list)
    for feature in features:
        properties = feature.get('properties') or {}
        region_id = properties.get('id')
        if not region_id:
            raise ValueError('a feature has no id')
        geometry = feature.get('geometry')
        if not geometry:
            raise ValueError(f'{region_id}: no geometry')
        start = _parsed(properties.get('start_date')) or DEFAULT_START
        end = _parsed(properties.get('end_date'))
        by_key[(region_id, start, end)].append(_polygonal(region_id, geometry))
    return {
        key: geoms[0] if len(geoms) == 1 else unary_union(geoms)
        for key, geoms in by_key.items()
    }


def _polygonal(region_id, geometry):
    """Return the valid, 2D, polygonal part of a GeoJSON geometry.

    Some files mix 2D and 3D (Z) features, which PostGIS cannot collect in
    one coverage; a self-intersecting ring is made valid as a polygon plus a
    line, which no MultiPolygon column takes.
    """
    geom = shapely.force_2d(shape(geometry))
    if not geom.is_valid:
        geom = shapely.make_valid(geom)
    polygons = list(_polygon_parts(geom))
    if not polygons:
        raise ValueError(f'{region_id}: no polygon left once made valid')
    return polygons[0] if len(polygons) == 1 else unary_union(polygons)


def _polygon_parts(geom):
    if not geom.is_empty:
        if geom.geom_type in ('Polygon', 'MultiPolygon'):
            yield geom
        elif geom.geom_type == 'GeometryCollection':
            for part in geom.geoms:
                yield from _polygon_parts(part)


def _parsed(value):
    return date.fromisoformat(value) if value else None


def _country_of(region_id):
    # never the provider of a bulletin (service_of in caaml.py): ES-CT-L-04
    # is ICGC's, not Lauegi's ES-CT-L, which only publishes L-01..03
    return region_id.split('-', 1)[0]


def _upsert_polygons(session, rows):
    """Upsert the regions of one file: never deletes, idempotent, valid.

    Stages the raw (WGS84) geometries in a temp table, simplifies them
    together (one coverage: the regions of a file tile each other) with
    `ST_CoverageSimplify` when the coverage is valid (PostGIS >= 3.4), else
    `ST_SimplifyPreserveTopology` on each one; `ST_MakeValid` is a last guard
    (the polygons are already valid and 2D, see `_grouped`).
    """
    session.execute(
        text(
            """
            CREATE TEMP TABLE IF NOT EXISTS avalanche_region_staging (
                region_id text, start_date date, end_date date,
                country text, source text, names jsonb, geom4326 geometry
            ) ON COMMIT DROP
            """
        )
    )
    session.execute(text('TRUNCATE avalanche_region_staging'))
    session.execute(
        text(
            """
            INSERT INTO avalanche_region_staging
                (region_id, start_date, end_date, country, source, names, geom4326)
            VALUES (
                :region_id, :start_date, :end_date, :country, :source,
                CAST(:names AS jsonb),
                ST_CollectionExtract(
                    ST_MakeValid(ST_Force2D(
                        ST_SetSRID(ST_GeomFromText(:wkt), 4326))), 3)
            )
            """
        ),
        rows,
    )
    method = _simplify(session)
    session.execute(
        text(
            """
            INSERT INTO guidebook.avalanche_regions
                (region_id, start_date, end_date, country, source, names,
                 geom, geom_simplified, updated_at)
            SELECT s.region_id, s.start_date, s.end_date, s.country, s.source,
                   s.names,
                   ST_Multi(ST_Transform(s.geom4326, 3857)),
                   ST_Multi(ST_Transform(COALESCE(x.geom4326, s.geom4326), 3857)),
                   clock_timestamp()
            FROM avalanche_region_staging s
            LEFT JOIN avalanche_region_simplified x
                ON x.region_id = s.region_id AND x.start_date = s.start_date
            ON CONFLICT (region_id, start_date) DO UPDATE SET
                end_date = EXCLUDED.end_date,
                country = EXCLUDED.country,
                source = EXCLUDED.source,
                geom = EXCLUDED.geom,
                geom_simplified = EXCLUDED.geom_simplified,
                updated_at = EXCLUDED.updated_at
            WHERE guidebook.avalanche_regions.geom
                      IS DISTINCT FROM EXCLUDED.geom
               OR guidebook.avalanche_regions.geom_simplified
                      IS DISTINCT FROM EXCLUDED.geom_simplified
               OR guidebook.avalanche_regions.end_date
                      IS DISTINCT FROM EXCLUDED.end_date
            """
        )
    )
    session.execute(text('DROP TABLE avalanche_region_staging'))
    session.execute(text('DROP TABLE IF EXISTS avalanche_region_simplified'))
    return method


def _simplify(session):
    """Simplify the staged regions: coverage first, per-polygon as a fallback.

    The current regions and the retired ones are separate coverages (they
    overlap each other by construction). Any PostGIS error, the validity
    check included, falls back to `ST_SimplifyPreserveTopology` for that
    group instead of failing the source.
    """
    session.execute(
        text(
            """
            CREATE TEMP TABLE avalanche_region_simplified ON COMMIT DROP AS
            SELECT region_id, start_date, geom4326
            FROM avalanche_region_staging WITH NO DATA
            """
        )
    )
    methods = {_simplify_group(session, current) for current in (True, False)}
    return 'fallback' if 'fallback' in methods else 'coverage'


def _simplify_group(session, current):
    params = {'tol': TOLERANCE_DEGREES, 'current': current}
    try:
        with session.begin_nested():
            # ST_CoverageInvalidEdges answers unexpected artifacts, not an
            # error (ST_CoverageSimplify's own doc): checked first, rather
            # than relied on to raise
            invalid = session.execute(text(_INVALID_EDGES_SQL), params).scalar()
            if not invalid:
                session.execute(text(_COVERAGE_SQL), params)
                return 'coverage'
    except DBAPIError:
        log.warning('ST_CoverageSimplify failed, falling back', exc_info=True)
    session.execute(text(_FALLBACK_SQL), params)
    return 'fallback'


_INVALID_EDGES_SQL = """
    SELECT count(*) FROM (
        SELECT ST_CoverageInvalidEdges(geom4326) OVER () AS edge
        FROM avalanche_region_staging
        WHERE (end_date IS NULL) = :current
    ) e WHERE edge IS NOT NULL
"""
_FALLBACK_SQL = """
    INSERT INTO avalanche_region_simplified
    SELECT region_id, start_date,
           ST_SetSRID(ST_SimplifyPreserveTopology(geom4326, :tol), 4326)
    FROM avalanche_region_staging
    WHERE (end_date IS NULL) = :current
"""
_COVERAGE_SQL = """
    INSERT INTO avalanche_region_simplified
    SELECT region_id, start_date,
           ST_SetSRID(ST_CoverageSimplify(geom4326, :tol) OVER (), 4326)
    FROM avalanche_region_staging
    WHERE (end_date IS NULL) = :current
"""
