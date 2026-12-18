"""The partner routes: their table and their waypoints (`jobs.partner_routes`)."""

import dataclasses
import datetime
from collections import Counter

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from c2corg_api.jobs import harvest_partner_outings as job
from c2corg_api.jobs import partner_routes
from c2corg_api.jobs.partner_waypoints import link_waypoints
from c2corg_api.models.partner_outing import (
    PartnerOuting,
    PartnerRoute,
    PartnerRouteWaypoint,
)
from c2corg_api.partners.lookups import MemoryLookupCache
from c2corg_api.partners.model import FetchResult, HarvestedRoute
from c2corg_api.tests.jobs.test_harvest_partner_outings import NOW, SETTINGS, outing
from c2corg_api.tests.jobs.test_partner_locations import make_area, make_waypoint

DAY = datetime.timedelta(days=1)
TODAY = NOW.date()


@pytest.fixture
def db(db_connection):
    """A session whose commits and rollbacks stay in the test's transaction."""
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


@pytest.fixture
def world(db):
    """A summit and the parking below it."""
    return {
        'summit': make_waypoint(db, {'fr': 'Pic Test'}, 2500, 6.5, 45.5),
        'other': make_waypoint(db, {'fr': 'Pic Autre'}, 2600, 6.9, 45.9),
        'parking': make_waypoint(db, {'fr': 'Parking'}, None, 6.4, 45.4, 'access'),
    }


def route(external_id='10', title='Route', **kwargs):
    return HarvestedRoute(external_id, title, **kwargs)


def store(db, *outings, now=NOW, source=None):
    """Run what a source run does with its outings."""
    if source:
        outings = [dataclasses.replace(o, source=source) for o in outings]
    return job._store(
        db,
        FetchResult(outings=list(outings)),
        datetime.timedelta(0),
        now,
        SETTINGS,
        Counter(),
        MemoryLookupCache(),
    )


def routes_of(db, source='fake'):
    db.expire_all()
    rows = db.scalars(select(PartnerRoute).where(PartnerRoute.source == source))
    return {row.external_id: row for row in rows}


def links_of(db, external_id='10', source='fake'):
    """Return {(role, document id): (method, score)} of a route."""
    db.expire_all()
    rows = db.scalars(
        select(PartnerRouteWaypoint)
        .join(PartnerRoute, PartnerRoute.id == PartnerRouteWaypoint.route_id)
        .where(PartnerRoute.source == source, PartnerRoute.external_id == external_id)
    )
    return {(r.role, r.document_id): (r.method, r.score) for r in rows}


# -- the row ---------------------------------------------------------------------


def test_a_run_stores_the_routes_its_outings_name(db):
    store(
        db,
        outing(
            '1',
            date=TODAY - 2 * DAY,
            lang='it',
            routes=(route(title='Old title'), route('11', 'Other')),
        ),
        outing(
            '2',
            date=TODAY - DAY,
            lang='fr',
            activities=('snowshoeing',),
            routes=(route(title='New title', url='https://fake.example/r/10'),),
        ),
    )
    rows = routes_of(db)
    assert sorted(rows) == ['10', '11']
    row = rows['10']
    # the newest outing's data lead, the activities are the union
    assert (row.title, row.title_date, row.lang) == ('New title', TODAY - DAY, 'fr')
    assert row.url == 'https://fake.example/r/10'
    assert row.activities == ['skitouring', 'snowshoeing']
    assert row.first_seen_at == row.last_seen_at == NOW
    assert rows['11'].lang == 'it'


def test_the_link_of_a_route_is_stored_only_when_the_adapter_cannot_build_it(db):
    store(
        db,
        outing('1', routes=(route('565', 'A', url='https://skitour.fr/x'),)),
        source='skitour',
    )
    assert routes_of(db, 'skitour')['565'].url is None


def test_an_older_outing_does_not_replace_the_title(db):
    store(db, outing('1', date=TODAY - DAY, routes=(route(title='Recent'),)))
    store(
        db,
        outing('2', date=TODAY - 30 * DAY, routes=(route(title='Old'),)),
        now=NOW + DAY,
    )
    row = routes_of(db)['10']
    assert (row.title, row.title_date) == ('Recent', TODAY - DAY)
    assert row.first_seen_at == NOW
    assert row.last_seen_at == NOW + DAY


def test_an_outing_that_does_not_name_its_routes_stores_none(db):
    store(db, outing('1'), outing('2', routes=()))
    assert routes_of(db) == {}


def test_a_route_stays_when_an_outing_drops_it(db):
    store(db, outing('1', routes=(route(),)))
    store(db, outing('1', routes=()))
    assert list(routes_of(db)) == ['10']


# -- the facts -------------------------------------------------------------------


def test_the_outing_that_followed_the_route_alone_gives_its_figures(db):
    alone = outing(
        '1',
        elevation_max=2500,
        height_diff_up=900,
        orientations=('N',),
        ski_rating_min='2.1',
        ski_rating_max='3.1',
        routes=(route(),),
    )
    store(db, alone)
    row = routes_of(db)['10']
    assert row.facts is None
    assert row.outing_facts == {
        'elevation_max': 2500,
        'height_diff_up': 900,
        'orientations': ['N'],
        'ski_rating': '3.1',
        'ski_rating_min': '2.1',
    }
    assert row.outing_facts_date == alone.date
    assert row.facts_fetched_at is None


def test_the_facts_of_the_site_are_kept_apart_from_those_of_the_outings(db):
    site = route(facts={'elevation_max': 2510, 'global_rating': 'AD'})
    store(db, outing('1', elevation_max=2500, height_diff_up=900, routes=(site,)))
    row = routes_of(db)['10']
    assert row.facts == {'elevation_max': 2510, 'global_rating': 'AD'}
    assert row.outing_facts == {'elevation_max': 2500, 'height_diff_up': 900}
    assert row.facts_fetched_at == NOW

    # a sighting without facts changes none of the site's, and the outings'
    # figures follow their newest outing
    store(
        db,
        outing('2', date=TODAY + DAY, elevation_max=2520, routes=(route(),)),
        now=NOW + DAY,
    )
    row = routes_of(db)['10']
    assert row.facts == {'elevation_max': 2510, 'global_rating': 'AD'}
    assert row.outing_facts == {'elevation_max': 2520, 'height_diff_up': 900}
    assert row.facts_fetched_at == NOW

    # a new reading of the site replaces the keys it has, and keeps the others
    store(db, outing('3', routes=(route(facts={'global_rating': 'D'}),)), now=NOW + DAY)
    row = routes_of(db)['10']
    assert row.facts == {'elevation_max': 2510, 'global_rating': 'D'}
    assert row.facts_fetched_at == NOW + DAY


def test_the_newest_outing_leads_the_figures_of_the_outings(db):
    def trip(external_id, days_ago, **figures):
        day = TODAY - days_ago * DAY
        return outing(external_id, date=day, routes=(route(),), **figures)

    store(db, trip('1', 2, elevation_max=2500, height_diff_up=900))
    store(db, trip('2', 1, elevation_max=2520), now=NOW + DAY)
    assert routes_of(db)['10'].outing_facts == {
        'elevation_max': 2520,
        'height_diff_up': 900,
    }

    # an outing older than those, backfilled later, only fills what is missing
    store(
        db,
        trip('3', 30, elevation_max=2000, height_diff_up=100, orientations=('E',)),
        now=NOW + DAY,
    )
    assert routes_of(db)['10'].outing_facts == {
        'elevation_max': 2520,
        'height_diff_up': 900,
        'orientations': ['E'],
    }


def test_an_older_alone_outing_does_not_lead_a_newer_one_of_two_routes(db):
    # the newest outing names two routes: it says nothing of either, but it must not
    # make an older outing that followed the route alone the newest
    store(db, outing('1', date=TODAY - DAY, elevation_max=3000, routes=(route(),)))
    store(
        db,
        outing('2', date=TODAY - 2 * DAY, elevation_max=3100, routes=(route(),)),
        now=NOW + DAY,
    )
    store(
        db,
        outing('3', date=TODAY, elevation_max=3500, routes=(route('10'), route('11'))),
        now=NOW + 2 * DAY,
    )
    assert routes_of(db)['10'].outing_facts == {'elevation_max': 3000}


def test_an_outing_of_two_routes_says_nothing_of_either(db):
    store(db, outing('1', elevation_max=2500, routes=(route('10'), route('11'))))
    assert routes_of(db)['10'].outing_facts is None
    assert routes_of(db)['11'].outing_facts is None


def test_the_licence_is_the_one_of_the_facts_the_adapter_reads(db):
    with_facts = route('565', 'A', facts={'height_diff_up': 900})
    store(db, outing('1', routes=(with_facts, route('566', 'B'))), source='skitour')
    rows = routes_of(db, 'skitour')
    assert rows['565'].licence == 'CC BY-SA 4.0'
    assert rows['566'].licence is None
    store(db, outing('2', routes=(route('565', 'A'),)), source='skitour')
    assert routes_of(db, 'skitour')['565'].licence == 'CC BY-SA 4.0'


# -- the point -------------------------------------------------------------------


def point_of(db, external_id='10'):
    db.expire_all()
    row = db.execute(
        select(
            PartnerRoute.geom_quality,
            func.ST_X(func.ST_Transform(PartnerRoute.geom, 4326)),
            func.ST_Y(func.ST_Transform(PartnerRoute.geom, 4326)),
        ).where(PartnerRoute.external_id == external_id)
    ).one()
    return row[0], None if row[1] is None else (round(row[1], 3), round(row[2], 3))


def test_the_point_of_a_route_is_its_start_else_the_point_of_an_outing(db):
    summit = outing('1', lon=6.5, lat=45.5, geom_quality='summit', routes=(route(),))
    store(db, summit)
    assert point_of(db) == ('summit', (6.5, 45.5))

    # the guesses of the job (`summit_match`) are not where the route is
    store(
        db,
        outing('9', lon=7, lat=46, geom_quality='summit_match', routes=(route('11'),)),
    )
    assert point_of(db, '11') == ('none', None)

    start = route(facts={'start': {'lon': 6.4, 'lat': 45.4}})
    store(db, outing('2', routes=(start,)), now=NOW + DAY)
    assert point_of(db) == ('start', (6.4, 45.4))

    # a summit never replaces the start of the site
    store(db, summit, now=NOW + 2 * DAY)
    assert point_of(db) == ('start', (6.4, 45.4))


def test_an_older_outing_does_not_move_the_point_of_a_route(db):
    newest = outing(
        '1',
        date=TODAY - DAY,
        lon=6.5,
        lat=45.5,
        geom_quality='summit',
        routes=(route(),),
    )
    older = outing(
        '2',
        date=TODAY - 25 * DAY,
        lon=7,
        lat=46,
        geom_quality='summit',
        routes=(route(),),
    )
    store(db, newest)
    store(db, older, now=NOW + DAY)
    assert point_of(db) == ('summit', (6.5, 45.5))

    # a newer one does
    newer = outing('3', lon=6.6, lat=45.6, geom_quality='route', routes=(route(),))
    store(db, newer, now=NOW + 2 * DAY)
    assert point_of(db) == ('route', (6.6, 45.6))

    # and the point comes from the route's outings only when it had none
    store(db, outing('4', date=TODAY - 40 * DAY, routes=(route('11'),)))
    store(db, older, now=NOW + 3 * DAY)
    assert point_of(db) == ('route', (6.6, 45.6))


def test_last_seen_never_goes_back(db):
    store(db, outing('1', routes=(route(),)), now=NOW + 2 * DAY)
    store(db, outing('1', routes=(route(),)), now=NOW)
    db.expire_all()
    assert routes_of(db)['10'].last_seen_at == NOW + 2 * DAY


def test_the_areas_of_a_route_are_those_of_its_point(db):
    box = 'SRID=3857;POLYGON((0 0,0 9000000,9000000 9000000,9000000 0,0 0))'
    area = make_area(db, 4242, 'range', box)
    store(db, outing('1', lon=6.5, lat=45.5, geom_quality='start', routes=(route(),)))
    store(
        db, outing('2', lon=-6.5, lat=45.5, geom_quality='start', routes=(route('11'),))
    )
    assert routes_of(db)['10'].area_ids == [area.document_id]
    assert routes_of(db)['11'].area_ids == []


# -- the waypoints ---------------------------------------------------------------


def test_the_places_the_site_gives_of_a_route_are_linked(db, world):
    facts = {
        'start': {'lon': 6.4, 'lat': 45.4},
        'summits': [{'name': 'Pic Test', 'elevation': 2500}],
    }
    store(db, outing('1', routes=(route(facts=facts),)))
    assert links_of(db) == {
        ('start', world['parking']): ('geom', pytest.approx(0, abs=2)),
        ('summit', world['summit']): ('name', None),
    }


def test_the_places_are_replaced_each_time_the_site_is_read(db, world):
    start = route(facts={'start': {'lon': 6.4, 'lat': 45.4}})
    store(db, outing('1', routes=(start,)))
    assert [role for role, _ in links_of(db)] == ['start']

    # read again, with another place: the link of the old one goes
    summit = route(facts={'summits': [{'name': 'Pic Autre', 'elevation': 2600}]})
    store(db, outing('1', routes=(summit,)), now=NOW + DAY)
    assert links_of(db) == {('summit', world['other']): ('name', None)}

    # not read this time: nothing changes
    store(db, outing('1', routes=(route(),)), now=NOW + 2 * DAY)
    assert links_of(db) == {('summit', world['other']): ('name', None)}


def test_the_outings_that_followed_a_route_alone_link_it(db, world):
    def trip(external_id, *routes, name='Pic Test'):
        return outing(external_id, summit_name=name, elevation_max=2500, routes=routes)

    store(db, trip('1', route()), trip('2', route()), trip('3', route(), route('11')))
    # the score is the number of outings that agree; the one of two routes counts
    # for neither
    assert links_of(db) == {('summit', world['summit']): ('outing', 2)}
    assert links_of(db, '11') == {}


def test_the_links_of_the_outings_follow_them(db, world):
    store(
        db, outing('1', summit_name='Pic Test', elevation_max=2500, routes=(route(),))
    )
    assert links_of(db) == {('summit', world['summit']): ('outing', 1)}
    # the outing is read again and now goes elsewhere
    store(
        db,
        outing('1', summit_name='Pic Autre', elevation_max=2600, routes=(route(),)),
        now=NOW + DAY,
    )
    assert links_of(db) == {('summit', world['other']): ('outing', 1)}


def test_the_links_of_a_route_an_outing_no_longer_names_are_dropped(db, world):
    def trip(external_id, routes, date):
        return outing(
            external_id,
            summit_name='Pic Test',
            elevation_max=2500,
            routes=routes,
            date=date,
        )

    store(db, trip('1', (route(),), TODAY))
    assert links_of(db) == {('summit', world['summit']): ('outing', 1)}
    # the outing is read again, and names no route: the route loses its link
    store(db, trip('1', (), TODAY), now=NOW + DAY)
    assert links_of(db) == {}


def test_a_place_of_the_site_stays_over_the_same_link_of_the_outings(db, world):
    facts = {'summits': [{'name': 'Pic Test', 'elevation': 2500}]}
    store(
        db,
        outing(
            '1',
            summit_name='Pic Test',
            elevation_max=2500,
            routes=(route(facts=facts),),
        ),
    )
    assert links_of(db) == {('summit', world['summit']): ('name', None)}


def test_the_purge_refreshes_the_links_and_areas_of_the_routes(db, world):
    old = TODAY - 10 * DAY
    store(db, outing('1', date=old, summit_name='Pic Test', routes=(route(),)))
    assert links_of(db) == {('summit', world['summit']): ('outing', 1)}

    assert job.purge_partner_outings(db, NOW, 5) == 1
    # nobody followed the route any more: the links its outings gave are gone,
    # the route itself stays
    assert links_of(db) == {}
    assert '10' in routes_of(db)


def test_a_manual_link_is_never_replaced(db, world):
    store(db, outing('1', routes=(route(),)))
    row = routes_of(db)['10']
    db.add(
        PartnerRouteWaypoint(
            route_id=row.id, document_id=world['other'], role='summit', method='manual'
        )
    )
    db.commit()
    facts = {'summits': [{'name': 'Pic Test', 'elevation': 2500}]}
    store(db, outing('1', routes=(route(facts=facts),)), now=NOW + DAY)
    assert links_of(db) == {
        ('summit', world['other']): ('manual', None),
        ('summit', world['summit']): ('name', None),
    }


def test_the_links_go_with_their_route_and_their_waypoint(db, world):
    store(
        db, outing('1', summit_name='Pic Test', elevation_max=2500, routes=(route(),))
    )
    db.execute(PartnerRoute.__table__.delete())
    assert db.scalar(select(func.count()).select_from(PartnerRouteWaypoint)) == 0


# -- the fill ---------------------------------------------------------------------


def test_the_fill_writes_the_routes_of_the_outings_stored_before_the_table(db, world):
    now = NOW - 5 * DAY
    stored = [
        outing(
            '1',
            date=TODAY - 3 * DAY,
            elevation_max=2500,
            summit_name='Pic Test',
            routes=(route(title='Old'),),
        ),
        outing(
            '2',
            date=TODAY - DAY,
            summit_name='Pic Test',
            elevation_max=2500,
            routes=(route(title='New'), route('11', 'Other')),
        ),
        outing('3'),
    ]
    # what the harvest did before routes had a table
    job.upsert_outings(db, stored, now)
    link_waypoints(db, MemoryLookupCache(), stored)
    db.commit()
    assert routes_of(db) == {}

    assert partner_routes.fill_routes(db, NOW, batch=1) == 2
    rows = routes_of(db)
    assert sorted(rows) == ['10', '11']
    assert (rows['10'].title, rows['10'].title_date) == ('New', TODAY - DAY)
    # the outing that followed the route alone gives its figures and its links
    assert rows['10'].outing_facts == {'elevation_max': 2500}
    assert links_of(db) == {('summit', world['summit']): ('outing', 1)}
    assert links_of(db, '11') == {}

    # again: nothing changes
    before = {k: (r.title, r.outing_facts, r.first_seen_at) for k, r in rows.items()}
    partner_routes.fill_routes(db, NOW + DAY)
    after = {
        k: (r.title, r.outing_facts, r.first_seen_at) for k, r in routes_of(db).items()
    }
    assert after == before
    assert db.scalar(select(func.count()).select_from(PartnerOuting)) == 3
