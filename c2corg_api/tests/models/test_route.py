import json

import pytest
from geomet import wkb

from c2corg_api.ext.wkb import geojson_from_wkbelement, wkbelement_from_geojson
from c2corg_api.models.document import ArchiveDocumentGeometry, DocumentGeometry
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.tests import assert_coordinates_equal


def test_to_archive():
    route = Route(
        document_id=1,
        activities=['skitouring'],
        elevation_max=1200,
        locales=[
            RouteLocale(id=2, lang='en', title='A', description='abc', gear='...'),
            RouteLocale(id=3, lang='fr', title='B', description='bcd', gear='...'),
        ],
    )

    route_archive = route.to_archive()

    assert route_archive.id is None
    assert route_archive.document_id == route.document_id
    assert route_archive.activities == route.activities
    assert route_archive.elevation_max == route.elevation_max

    archive_locals = route.get_archive_locales()

    assert len(archive_locals) == 2
    locale = route.locales[0]
    locale_archive = archive_locals[0]
    assert locale_archive is not locale
    assert locale_archive.id is None
    assert locale_archive.lang == locale.lang
    assert locale_archive.title == locale.title
    assert locale_archive.description == locale.description
    assert locale_archive.gear == locale.gear


@pytest.mark.usefixtures('db_connection')
def test_geometry_update():
    """Check that a track is updated for new positions or elevations, and
    that one sent without elevations keeps the stored ones.
    """
    geom1 = wkbelement_from_geojson(
        json.loads(
            '{"type": "LineString", "coordinates": '
            + '[[635956, 5723604, 1200], [635966, 5723644, 1210]]}'
        ),
        3857,
    )
    route_db = Route(
        document_id=1,
        activities=['hiking'],
        geometry=DocumentGeometry(document_id=1, geom=None, geom_detail=geom1),
    )

    geom2 = wkbelement_from_geojson(
        json.loads(
            '{"type": "LineString", "coordinates": '
            + '[[635956, 5723604], [635966, 5723644]]}'
        ),
        3857,
    )
    route_in = Route(
        document_id=1,
        activities=['hiking'],
        geometry=DocumentGeometry(geom=None, geom_detail=geom2),
    )
    route_db.update(route_in)
    assert route_db.geometry.geom_detail is geom1

    geom4 = wkbelement_from_geojson(
        json.loads(
            '{"type": "LineString", "coordinates": '
            + '[[635956, 5723604, 9999], [635966, 5723644, 9999]]}'
        ),
        3857,
    )
    route_in = Route(
        document_id=1,
        activities=['hiking'],
        geometry=DocumentGeometry(geom=None, geom_detail=geom4),
    )
    route_db.update(route_in)
    assert route_db.geometry.geom_detail is geom4

    geom3 = wkbelement_from_geojson(
        json.loads(
            '{"type": "LineString", "coordinates": '
            + '[[635956, 5723608, 1200], [635966, 5723644, 1210]]}'
        ),
        3857,
    )
    route_in = Route(
        document_id=1,
        activities=['hiking'],
        geometry=DocumentGeometry(geom=None, geom_detail=geom3),
    )
    route_db.update(route_in)
    assert route_db.geometry.geom_detail is geom3


def _track(positions):
    track = {'type': 'LineString', 'coordinates': positions}
    return wkbelement_from_geojson(track, 3857)


def _positions(geometry):
    return wkb.loads(bytes(geometry.geom_detail.data))['coordinates']


@pytest.mark.usefixtures('db_connection')
def test_geometry_update_keeps_omitted_values():
    """Check that new elevations sent without times keep the stored times,
    and that the horizontal tolerance alone does not update a track.
    """
    stored = _track([[0, 0, 1200, 1000], [10, 40, 1210, 1040]])
    geometry = DocumentGeometry(document_id=1, geom=None, geom_detail=stored)
    route = Route(document_id=1, activities=['hiking'], geometry=geometry)

    def update(positions):
        geometry_in = DocumentGeometry(geom=None, geom_detail=_track(positions))
        route.update(Route(document_id=1, activities=['hiking'], geometry=geometry_in))

    update([[0.6, 0], [10.6, 40]])
    assert route.geometry.geom_detail is stored

    update([[0, 0, 1500], [10, 40, 0]])
    assert _positions(route.geometry) == [[0, 0, 1500, 1000], [10, 40, 0, 1040]]


@pytest.mark.usefixtures('db_connection')
def test_geometry_revert_removes_added_values():
    """Check that reverting to an archived track also removes the values it
    did not have.
    """
    stored = _track([[0, 0, 1200], [10, 40, 1210]])
    geometry = DocumentGeometry(document_id=1, geom=None, geom_detail=stored)
    archive = ArchiveDocumentGeometry(geom=None, geom_detail=_track([[0, 0], [10, 40]]))

    assert not geometry.almost_equals(archive)
    geometry.update(archive)
    assert _positions(geometry) == [[0, 0], [10, 40]]


def test_simplify(session):
    geom = wkbelement_from_geojson(
        json.loads(
            '{"type": "LineString", "coordinates": '
            + '[[635900, 5723600], [635902, 5723600], [635905, 5723600]]}'
        ),
        3857,
    )
    route = Route(
        activities=['hiking'],
        geometry=DocumentGeometry(geom=None, geom_detail=geom),
    )
    session.add(route)
    session.flush()

    # check that the line was simplified on insertion
    simplified_geom = route.geometry
    session.refresh(simplified_geom)
    geojson = json.loads(geojson_from_wkbelement(simplified_geom.geom_detail))
    assert len(geojson['coordinates']) == 2

    # check that the line was simplified after an update
    route.geometry.geom_detail = wkbelement_from_geojson(
        json.loads(
            '{"type": "LineString", "coordinates": '
            + '[[635901, 5723600], [635902, 5723600], [635905, 5723600]]}'
        ),
        3857,
    )

    session.flush()
    simplified_geom = route.geometry
    session.refresh(simplified_geom)
    geojson = json.loads(geojson_from_wkbelement(simplified_geom.geom_detail))
    assert len(geojson['coordinates']) == 2
    assert_coordinates_equal([635901, 5723600], geojson['coordinates'][0])
