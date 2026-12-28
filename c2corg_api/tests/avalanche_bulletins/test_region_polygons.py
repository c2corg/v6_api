"""The harvester, storage and #2685 helper of the EAWS region polygons."""

import datetime
import json
from unittest.mock import Mock, patch

import pytest
import requests
from shapely import wkt
from sqlalchemy import func, select, text

from c2corg_api.avalanche_bulletins import region_polygons
from c2corg_api.avalanche_bulletins.region_polygons import (
    COUNTRIES,
    NAME_LANGS,
    RegionsHarvester,
    regions_for_geometry,
)
from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import Payload
from c2corg_api.models.avalanche_region import AvalancheRegion
from c2corg_api.models.document import Document, DocumentGeometry
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401


def feature(region_id, coordinates, start_date=None, end_date=None, multi=True):
    properties = {'id': region_id}
    if start_date:
        properties['start_date'] = start_date
    if end_date:
        properties['end_date'] = end_date
    geometry = (
        {'type': 'MultiPolygon', 'coordinates': [coordinates]}
        if multi
        else {'type': 'Polygon', 'coordinates': coordinates}
    )
    return {'type': 'Feature', 'properties': properties, 'geometry': geometry}


def collection(*features):
    return json.dumps({'type': 'FeatureCollection', 'features': list(features)})


# two adjacent squares (a valid coverage: they share the x=1 edge), one a
# Polygon, the other a MultiPolygon, neither with a start_date (null start)
SQUARE_01 = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
SQUARE_02 = [[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]]
TWO_REGIONS = collection(
    feature('TEST-01', [SQUARE_01]),
    feature('TEST-02', [SQUARE_02], multi=False),
)

# TEST-03 re-cut on 2025-01-01: the old shape (no start_date, an end_date),
# split across two features (as 9 ids of IT-25 are) that union into the full
# square; the new one (a start_date, no end_date) is the same square whole
OLD_LEFT = [[[3, 0], [3.5, 0], [3.5, 1], [3, 1], [3, 0]]]
OLD_RIGHT = [[[3.5, 0], [4, 0], [4, 1], [3.5, 1], [3.5, 0]]]
NEW_WHOLE = [[[3, 0], [4, 0], [4, 1], [3, 1], [3, 0]]]
RECUT = collection(
    feature('TEST-03', OLD_LEFT, end_date='2025-01-01'),
    feature('TEST-03', OLD_RIGHT, end_date='2025-01-01'),
    feature('TEST-03', NEW_WHOLE, start_date='2025-01-01'),
)


def regions(session, source):
    return session.scalars(
        select(AvalancheRegion)
        .where(AvalancheRegion.source == source)
        .order_by(AvalancheRegion.region_id, AvalancheRegion.start_date)
    ).all()


def test_sources_and_urls():
    harvester = RegionsHarvester()
    sources = harvester.sources()
    assert len(COUNTRIES) == 36
    assert 'country:CH' in sources
    assert 'country:IT-23' in sources
    assert 'country:IT-MeteoMont' not in sources
    assert {f'names:{lang}' for lang in NAME_LANGS} <= set(sources)
    assert 'names:en' in sources
    assert harvester.url('country:CH') == (
        'https://regions.avalanches.org/micro-regions/CH_micro-regions.geojson.json'
    )
    assert harvester.url('names:en') == (
        'https://regions.avalanches.org/micro-regions_names/en.json'
    )
    assert harvester.host('country:CH') == 'regions.avalanches.org'
    # of c2c's default_langs: oc, pl, sk (eaws has them) are not c2c languages
    assert not ({'oc', 'pl', 'sk'} & set(NAME_LANGS))


def test_store_two_regions(session):
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    rows = regions(session, 'TEST')
    assert [(r.region_id, r.start_date.isoformat(), r.end_date) for r in rows] == [
        ('TEST-01', '1900-01-01', None),
        ('TEST-02', '1900-01-01', None),
    ]
    # both a Polygon and a MultiPolygon source feature are stored as one
    geom_types = session.execute(
        select(
            func.ST_GeometryType(AvalancheRegion.geom),
            func.ST_GeometryType(AvalancheRegion.geom_simplified),
        ).where(AvalancheRegion.source == 'TEST')
    ).all()
    assert geom_types == [('ST_MultiPolygon', 'ST_MultiPolygon')] * 2
    for row in rows:
        assert row.country == 'TEST'
        assert row.names == {}


def test_a_file_mixing_2d_and_3d_features_is_stored_and_served(session):
    flat = feature('TEST-01', [SQUARE_01])
    # same coverage, but with a Z on every vertex (as IT-23, SI, FR do)
    raised = feature('TEST-02', [[[x, y, 1200] for x, y in SQUARE_02]], multi=False)
    region_polygons._store_country(session, 'TEST', collection(flat, raised))
    session.flush()
    assert [r.region_id for r in regions(session, 'TEST')] == ['TEST-01', 'TEST-02']
    dims = session.execute(
        select(func.ST_NDims(AvalancheRegion.geom)).where(
            AvalancheRegion.source == 'TEST'
        )
    ).scalars()
    assert set(dims) == {2}
    served = region_polygons.feature_collection(
        session, datetime.date(2026, 1, 1), None, True, 'en'
    )
    assert {f['id'] for f in served['features']} >= {'TEST-01', 'TEST-02'}


def test_a_self_intersecting_polygon_is_stored_as_a_multipolygon(session):
    # a square with a spike: ST_MakeValid answers a polygon plus a line
    spiked = [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 1], [-1, 1], [0, 1], [0, 0]]]
    region_polygons._store_country(
        session, 'TEST', collection(feature('TEST-01', spiked))
    )
    session.flush()
    types = session.execute(
        select(
            func.ST_GeometryType(AvalancheRegion.geom),
            func.ST_GeometryType(AvalancheRegion.geom_simplified),
        ).where(AvalancheRegion.source == 'TEST')
    ).all()
    assert types == [('ST_MultiPolygon', 'ST_MultiPolygon')]
    area = session.scalar(
        select(func.ST_Area(AvalancheRegion.geom)).where(
            AvalancheRegion.source == 'TEST'
        )
    )
    assert area > 0


def test_a_feature_without_any_polygon_fails(session):
    line = {
        'type': 'Feature',
        'properties': {'id': 'TEST-01'},
        'geometry': {'type': 'LineString', 'coordinates': [[0, 0], [1, 1]]},
    }
    with pytest.raises(ValueError, match='TEST-01'):
        region_polygons._store_country(session, 'TEST', collection(line))


def test_nested_geometry_collection_retains_its_polygon(session):
    flat = feature('TEST-01', [SQUARE_01])
    flat['geometry'] = {
        'type': 'GeometryCollection',
        'geometries': [
            {
                'type': 'GeometryCollection',
                'geometries': [flat['geometry']],
            }
        ],
    }
    region_polygons._store_country(session, 'TEST', collection(flat))
    assert [r.region_id for r in regions(session, 'TEST')] == ['TEST-01']


def test_failed_coverage_check_does_not_abort_storage(session, monkeypatch):
    monkeypatch.setattr(
        region_polygons, '_INVALID_EDGES_SQL', 'SELECT missing_coverage_function()'
    )
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    assert [r.region_id for r in regions(session, 'TEST')] == ['TEST-01', 'TEST-02']


def test_current_and_retired_regions_are_simplified_apart(session, caplog):
    # the retired cut overlaps the current one: one coverage for both would
    # be invalid and fall back
    with caplog.at_level('INFO', logger=region_polygons.log.name):
        region_polygons._store_country(session, 'TEST', RECUT)
    assert 'coverage simplification' in caplog.text


def test_store_is_idempotent(session):
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    before = {r.region_id: r.updated_at for r in regions(session, 'TEST')}
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    after = {r.region_id: r.updated_at for r in regions(session, 'TEST')}
    assert before == after
    assert len(regions(session, 'TEST')) == 2


def test_duplicate_ids_unioned_and_recut_kept(session):
    region_polygons._store_country(session, 'TEST', RECUT)
    session.flush()
    rows = {
        (r.region_id, r.start_date.isoformat()): r for r in regions(session, 'TEST')
    }
    assert set(rows) == {('TEST-03', '1900-01-01'), ('TEST-03', '2025-01-01')}
    old = rows[('TEST-03', '1900-01-01')]
    assert old.end_date.isoformat() == '2025-01-01'
    new = rows[('TEST-03', '2025-01-01')]
    assert new.end_date is None
    # the two split parts (OLD_LEFT, OLD_RIGHT) union into the same area as
    # the new, single feature (NEW_WHOLE): same square
    old_area = session.scalar(
        select(func.ST_Area(AvalancheRegion.geom)).where(
            AvalancheRegion.region_id == 'TEST-03',
            AvalancheRegion.start_date == datetime.date(1900, 1, 1),
        )
    )
    new_area = session.scalar(
        select(func.ST_Area(AvalancheRegion.geom)).where(
            AvalancheRegion.region_id == 'TEST-03',
            AvalancheRegion.start_date == datetime.date(2025, 1, 1),
        )
    )
    assert old_area == pytest.approx(new_area, rel=1e-6)


def test_a_feature_without_id_fails_without_storing(session):
    bad = json.dumps(
        {
            'type': 'FeatureCollection',
            'features': [
                {
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {'type': 'Polygon', 'coordinates': [SQUARE_01]},
                }
            ],
        }
    )
    with pytest.raises(ValueError, match='no id'):
        region_polygons._store_country(session, 'BAD', bad)
    assert regions(session, 'BAD') == []


def test_not_a_feature_collection_fails(session):
    with pytest.raises(ValueError, match='FeatureCollection'):
        region_polygons._store_country(session, 'BAD', json.dumps({'type': 'Point'}))
    with pytest.raises(ValueError, match='invalid JSON'):
        region_polygons._store_country(session, 'BAD', b'not json')


def test_store_names_merges_independent_of_tick_order(session):
    names_en = json.dumps({'TEST-01': 'One', 'TEST-02': 'Two'})
    # the names tick runs before the regions are even harvested: nothing
    # matches yet, no error
    region_polygons._store_names(session, 'en', names_en)
    session.flush()
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    assert {r.region_id: r.names for r in regions(session, 'TEST')} == {
        'TEST-01': {},
        'TEST-02': {},
    }
    # a later names tick fills them in, in any additional language too
    region_polygons._store_names(session, 'en', names_en)
    region_polygons._store_names(session, 'fr', json.dumps({'TEST-01': 'Un'}))
    session.flush()
    assert {r.region_id: r.names for r in regions(session, 'TEST')} == {
        'TEST-01': {'en': 'One', 'fr': 'Un'},
        'TEST-02': {'en': 'Two'},
    }


def test_harvest(harvest_session, clock):  # noqa: F811
    def answer(content, etag=None):
        return Mock(status_code=200, ok=True, content=content, headers={'ETag': etag})

    def fake_get(url, headers=None, timeout=None):
        if 'TEST_micro-regions' in url:
            return answer(TWO_REGIONS.encode())
        if 'micro-regions_names/en.json' in url:
            return answer(json.dumps({'TEST-01': 'One'}).encode())
        return answer(b'', etag=None)

    harvester = RegionsHarvester()
    harvester.sources = lambda: ['country:TEST', 'names:en']
    with patch(
        'c2corg_api.avalanche_bulletins.region_polygons.requests.get',
        side_effect=fake_get,
    ):
        runner.harvest_tick(all_harvesters=[harvester], workers=1)
    harvest_session.expire_all()
    rows = {
        r.region_id: r.names
        for r in harvest_session.scalars(
            select(AvalancheRegion).where(AvalancheRegion.source == 'TEST')
        )
    }
    assert rows == {'TEST-01': {'en': 'One'}, 'TEST-02': {}}


def test_names_kept_until_their_country_is_harvested(harvest_session, clock):  # noqa: F811
    unavailable = Mock(status_code=503, ok=False, content=b'<html>', headers={})
    unavailable.raise_for_status.side_effect = requests.HTTPError('503')
    country_answer = [unavailable]

    def ok(content):
        return Mock(status_code=200, ok=True, content=content, headers={})

    def fake_get(url, headers=None, timeout=None):
        if 'TEST_micro-regions' in url:
            return country_answer[0]
        return ok(json.dumps({'TEST-01': 'One'}).encode())

    harvester = RegionsHarvester()
    harvester.sources = lambda: ['country:TEST', 'names:en']
    with patch(
        'c2corg_api.avalanche_bulletins.region_polygons.requests.get',
        side_effect=fake_get,
    ):
        runner.harvest_tick(all_harvesters=[harvester], workers=1)
        harvest_session.expire_all()
        country = harvest_session.get(HarvestSource, 'avalanche.regions:country:TEST')
        # an HTTP error is a failed fetch, not a success
        assert country.last_success is None
        assert country.error_count == 1
        assert regions(harvest_session, 'TEST') == []

        # the country is back; the names file is not even stored again
        country_answer[0] = ok(TWO_REGIONS.encode())
        clock.now += datetime.timedelta(days=8)
        runner.harvest_tick(all_harvesters=[harvester], workers=1)
    harvest_session.expire_all()
    assert {r.region_id: r.names for r in regions(harvest_session, 'TEST')} == {
        'TEST-01': {'en': 'One'},
        'TEST-02': {},
    }


def test_version_changes_with_any_row_update(session):
    day = datetime.date(2026, 1, 1)
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    before = region_polygons.version(session, day, None, False)
    # an update stamped earlier than the latest one: the maximum is unchanged
    session.execute(
        text(
            'UPDATE guidebook.avalanche_regions SET updated_at = '
            "updated_at - interval '1 hour' WHERE region_id = 'TEST-01'"
        )
    )
    assert region_polygons.version(session, day, None, False) != before


def test_regions_for_geometry_joins_documents_geometries(session):
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    # the region polygons are stored in EPSG:3857: place the route's point
    # inside TEST-01 only (degrees 0..1,0..1, reprojected)
    inside = session.scalar(
        text(
            'SELECT ST_AsText(ST_Centroid('
            "ST_Transform(ST_SetSRID(ST_GeomFromText('POINT(0.5 0.5)'), 4326), 3857)"
            '))'
        )
    )
    point = wkt.loads(inside)
    # a bare Document (not a Route: fewer not-null columns), the join of
    # #2685 is the same for any document type with a geom_detail
    route = Document(
        geometry=DocumentGeometry(geom_detail=f'SRID=3857;POINT({point.x} {point.y})'),
    )
    session.add(route)
    session.flush()

    geom_detail = (
        select(DocumentGeometry.geom_detail)
        .where(DocumentGeometry.document_id == route.document_id)
        .scalar_subquery()
    )
    ids = regions_for_geometry(session, geom_detail, region_polygons.DEFAULT_START)
    assert ids == ['TEST-01']
    # a day before the region even started (never, DEFAULT_START is the
    # earliest): none
    ids_before = regions_for_geometry(
        session, geom_detail, region_polygons.DEFAULT_START - datetime.timedelta(days=1)
    )
    assert ids_before == []


@pytest.mark.parametrize(
    ('region_id', 'names', 'lang', 'expected'),
    [
        ('AT-08-01', {'en': 'Mountains', 'de': 'Gebirge'}, 'fr', 'Gebirge'),
        (
            'AT-08-01',
            {'en': 'Mountains', 'fr': 'Mountains', 'de': 'Gebirge'},
            'fr',
            'Gebirge',
        ),
        (
            'AT-08-01',
            {'en': 'Mountains', 'fr': 'Monts', 'de': 'Gebirge'},
            'fr',
            'Monts',
        ),
        ('AT-08-01', {'en': 'Mountains', 'de': 'Gebirge'}, 'en', 'Mountains'),
        ('AT-08-01', {'en': 'Mountains', 'de': 'Gebirge'}, None, 'Mountains'),
        ('AT-08-01', {'en': 'Mountains'}, 'fr', 'Mountains'),
        ('DE-BY-11', {'en': 'Alps', 'de': 'Alpen'}, 'it', 'Alpen'),
        (
            'IT-32-BZ-01',
            {'en': 'Group', 'de': 'Gruppe', 'it': 'Gruppo'},
            'fr',
            'Gruppe',
        ),
        (
            'IT-32-TN-01',
            {'en': 'Group', 'de': 'Gruppe', 'it': 'Gruppo'},
            'fr',
            'Gruppo',
        ),
        ('ES-CT-01', {'en': 'Aran', 'ca': 'Aran ca', 'es': 'Aran es'}, 'fr', 'Aran ca'),
        ('ES-AR-01', {'en': 'North', 'es': 'Norte'}, 'de', 'Norte'),
        ('SI-1', {'en': 'West', 'sl': 'Zahodne'}, 'fr', 'Zahodne'),
        ('CH-1111', {'en': 'West', 'fr': 'West', 'de': 'Voralpen'}, 'fr', 'West'),
        ('FR-68', {}, 'fr', 'FR-68'),
    ],
)
def test_region_name(region_id, names, lang, expected):
    assert region_polygons.region_name(region_id, names, lang) == expected


def test_overridden_name(session):
    harvester = region_polygons.RegionsHarvester()
    harvester.store(
        session, 'country:FR', Payload(collection(feature('FR-68', OLD_LEFT)))
    )
    stored = harvester.store(
        session,
        'names:fr',
        Payload(json.dumps({'FR-68': 'Louchonnais'}).encode()),
    )
    assert stored.state == {'names': {'FR-68': 'Luchonnais'}}
    [row] = regions(session, 'FR')
    session.refresh(row)
    assert row.names == {'fr': 'Luchonnais'}
