"""Match the partner routes to the c2c summits, routes and access waypoints."""

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from c2corg_api.jobs.partner_route_matching import match_routes, pick_route, similarity
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.partner_outing import PartnerRouteDocument
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests.jobs.test_harvest_partner_outings import outing
from c2corg_api.tests.jobs.test_partner_locations_e2e import mercator
from c2corg_api.tests.jobs.test_partner_routes import route, routes_of, store


@pytest.fixture
def db(db_connection):
    """A session whose commits and rollbacks stay in the test's transaction."""
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


def waypoint(db, title, elevation, lon, lat, kind='summit'):
    x, y = mercator(lon, lat)
    wp = Waypoint(
        waypoint_type=kind,
        elevation=elevation,
        locales=[WaypointLocale(lang='fr', title=title)],
        geometry=DocumentGeometry(geom=f'SRID=3857;POINT({x} {y})'),
    )
    db.add(wp)
    db.flush()
    return wp.document_id


def c2c_route(db, summit_id, title, prefix='Pic Test'):
    r = Route(
        activities=['skitouring'],
        main_waypoint_id=summit_id,
        locales=[RouteLocale(lang='fr', title=title, title_prefix=prefix)],
    )
    db.add(r)
    db.flush()
    return r.document_id


def matches(db):
    db.expire_all()
    return {
        (m.role, m.document_id): (m.method, m.score)
        for m in db.scalars(select(PartnerRouteDocument))
    }


def test_match_the_summit_the_route_and_the_access(db):
    summit = waypoint(db, 'Pic Test', 2500, 6.5, 45.5)
    waypoint(db, 'Pic Test', 2300, 7.5, 45.5)  # same name, another altitude
    parking = waypoint(db, 'Parking', None, 6.4, 45.4, 'access')
    waypoint(db, 'Far parking', None, 6.4, 45.41, 'access')
    wanted = c2c_route(db, summit, 'Par le tunnel')
    c2c_route(db, summit, 'Face nord')
    store(
        db,
        [
            outing(
                '1',
                routes=(
                    route(
                        title='Pic Test, Par le tunnel',
                        summit_name='Pic Test',
                        elevation_max=2500,
                        start_lon=6.4005,
                        start_lat=45.4,
                    ),
                ),
            )
        ],
    )
    counts = match_routes(db)
    assert counts == {'summit': 1, 'route': 1, 'access': 1}
    found = matches(db)
    assert found[('summit', summit)] == ('name', None)
    assert found[('route', wanted)] == ('name', 1.0)
    assert (
        found[('access', parking)][0] == 'geom' and found[('access', parking)][1] < 50
    )


def test_the_geometry_tells_the_summits_of_a_name_apart_and_manual_stays(db):
    near = waypoint(db, 'Pic Test', None, 6.5, 45.5)
    far = waypoint(db, 'Pic Test', None, 7.5, 45.5)
    store(
        db,
        [
            outing(
                '1',
                routes=(
                    route('a', summit_name='Pic Test', lon=6.5004, lat=45.5),
                    route('b', summit_name='Pic Test'),
                ),
            )
        ],
    )
    match_routes(db)
    # by name alone, two summits are no match; by name and place, one is
    assert [(k, v[0]) for k, v in matches(db).items()] == [
        (('summit', near), 'name_geom')
    ]
    a = routes_of(db)['a']
    db.execute(delete(PartnerRouteDocument))
    db.add(
        PartnerRouteDocument(
            route_id=a.id, role='summit', document_id=far, method='manual'
        )
    )
    db.flush()
    match_routes(db, [a.id])
    assert set(matches(db)) == {('summit', far)}  # the matcher replaced nothing
    assert matches(db)[('summit', far)][0] == 'manual'


def test_titles():
    assert (
        similarity(
            'Roc Rouge, De St François Longchamp', 'Roc Rouge De St Francois Longchamp'
        )
        == 1
    )
    assert similarity('', 'x') == 0
    rows = [
        {
            'document_id': d,
            'activities': ['skitouring'],
            'title': t,
            'title_prefix': 'Pic',
        }
        for d, t in ((1, 'Par le tunnel'), (2, 'Par le tunnel est'), (3, 'Face nord'))
    ]
    assert pick_route('Pic, Face nord', ['skitouring'], rows) == (3, 1.0)
    assert pick_route('Pic, Face nord', ['hiking'], rows) is None  # no common activity
    assert pick_route('Pic, Autre', ['skitouring'], rows) is None  # too different
    twin = [*rows[:1], {**rows[0], 'document_id': 5}]
    assert pick_route('Pic, Par le tunnel', ['skitouring'], twin) is None
