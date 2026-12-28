"""Linking the partner outings to the c2c waypoints (`jobs.partner_waypoints`)."""

import datetime
from collections import Counter
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from c2corg_api.jobs import harvest_partner_outings as job
from c2corg_api.jobs import partner_waypoints as waypoints_job
from c2corg_api.jobs.partner_waypoints import link_waypoints
from c2corg_api.models.partner_outing import PartnerOuting, PartnerOutingWaypoint
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.partners.lookups import MemoryLookupCache
from c2corg_api.partners.model import FetchResult, HarvestedPlace, HarvestedRoute
from c2corg_api.tests.jobs.test_harvest_partner_outings import NOW, SETTINGS, outing
from c2corg_api.tests.jobs.test_partner_locations import make_waypoint


@pytest.fixture
def db(db_connection):
    """A session whose commits and rollbacks stay in the test's transaction."""
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


@pytest.fixture
def world(db):
    """A few summits, a pass, a parking, a redirected summit."""
    ids = {
        'test': make_waypoint(db, {'fr': 'Pic Test'}, 2500, 6.5, 45.5),
        # the same name, another altitude, far away
        'test_far': make_waypoint(db, {'fr': 'Pic Test'}, 2300, 7.5, 45.5),
        'col': make_waypoint(db, {'fr': 'Col Test'}, 2100, 6.6, 45.6, 'pass'),
        # two summits named alike, of the same altitude, 720 m apart
        'twin_a': make_waypoint(db, {'fr': 'Dôme Jumeau'}, 3000, 6.7, 45.7),
        'twin_b': make_waypoint(db, {'fr': 'Dôme Jumeau'}, 3000, 6.7, 45.7065),
        'parking': make_waypoint(db, {'fr': 'Parking'}, None, 6.4, 45.4, 'access'),
        'far_parking': make_waypoint(db, {'fr': 'Far'}, None, 6.4, 45.41, 'access'),
        'hut': make_waypoint(db, {'fr': 'Pic Hut'}, 2500, 6.5, 45.5, 'hut'),
    }
    gone = make_waypoint(db, {'fr': 'Pic Parti'}, 2500, 6.5, 45.5)
    db.get(Waypoint, gone).redirects_to = ids['test']
    db.flush()
    ids['gone'] = gone
    return ids


def summit(name, elevation=None, lon=None, lat=None):
    return HarvestedPlace('summit', name=name, elevation=elevation, lon=lon, lat=lat)


def store(db, *outings, now=NOW, lookups=None):
    """Run what a source run does with its outings: `_store`."""
    result = FetchResult(outings=list(outings))
    return job._store(
        db,
        result,
        datetime.timedelta(0),
        now,
        SETTINGS,
        Counter(),
        MemoryLookupCache() if lookups is None else lookups,
    )


def links(db, external_id='1', source='fake'):
    """Return {(role, document id): (position, method, score)} of an outing."""
    db.expire_all()
    rows = db.execute(
        select(PartnerOutingWaypoint)
        .join(PartnerOuting, PartnerOuting.id == PartnerOutingWaypoint.outing_id)
        .where(PartnerOuting.source == source, PartnerOuting.external_id == external_id)
    ).scalars()
    return {(r.role, r.document_id): (r.position, r.method, r.score) for r in rows}


def test_the_places_of_the_partner_are_linked_in_order(db, world):
    store(
        db,
        outing(
            '1',
            places=(
                summit('Pic Test', 2500, 6.5004, 45.5),
                summit('Col Test', 2100),
                summit('Unknown Peak', 3000),
                HarvestedPlace('start', lon=6.4005, lat=45.4),
            ),
        ),
    )
    found = links(db)
    # the position is the order among the places of the role
    assert found[('summit', world['test'])][:2] == (0, 'name_geom')
    assert found[('summit', world['test'])][2] < 50
    assert found[('summit', world['col'])] == (1, 'name', None)
    assert found[('start', world['parking'])][:2] == (0, 'geom')
    assert found[('start', world['parking'])][2] < 100
    assert len(found) == 3


def test_a_name_alone_needs_exactly_one_waypoint(db, world):
    # "Pic Test" at 2500 m: one waypoint within the altitude tolerance. With no
    # altitude: two of that name, so none
    store(db, outing('1', places=(summit('Pic Test', 2500),)))
    assert set(links(db)) == {('summit', world['test'])}
    store(db, outing('1', places=(summit('Pic Test'),)))
    assert links(db) == {}


def test_the_point_tells_the_waypoints_of_a_name_apart(db, world):
    # 'Pic Test' without an altitude: two waypoints, the point picks the near one
    store(db, outing('1', places=(summit('Pic Test', None, 6.5, 45.5003),)))
    assert [(k, v[1]) for k, v in links(db).items()] == [
        (('summit', world['test']), 'name_geom')
    ]
    # too far from both
    store(db, outing('1', places=(summit('Pic Test', None, 7.0, 45.5),)))
    assert links(db) == {}


def test_the_start_tells_the_waypoints_of_a_name_apart(db, world):
    # 'Pic Test' without an altitude: two waypoints 78 km apart, one 14 km from
    # the start of the outing
    start = HarvestedPlace('start', lon=6.4005, lat=45.4)
    store(db, outing('1', places=(summit('Pic Test'), start)))
    found = links(db)
    assert found[('summit', world['test'])][:2] == (0, 'name_geom')
    assert 13000 < found[('summit', world['test'])][2] < 15000
    # a start near neither: no guess
    store(
        db,
        outing(
            '1', places=(summit('Pic Test'), HarvestedPlace('start', lon=7.0, lat=45.4))
        ),
    )
    assert ('summit', world['test']) not in links(db)
    assert ('summit', world['test_far']) not in links(db)


def test_a_climbing_outing_starting_at_a_crag_is_linked_to_it(db, world):
    crag = make_waypoint(db, {'it': 'Falesia Test'}, 700, 8.0, 40.0, 'climbing_outdoor')
    # gulliver.it: the point is the crag, the title names no known summit
    climbing = {'activities': ('rock_climbing',), 'geom_quality': 'start'}
    store(db, outing('1', lon=8.001, lat=40.0, **climbing))
    assert [(k, v[1]) for k, v in links(db).items()] == [(('summit', crag), 'geom')]
    # too far from it, or not climbing: nothing
    store(db, outing('2', lon=8.005, lat=40.0, **climbing))
    store(db, outing('3', lon=8.001, lat=40.0, geom_quality='start'))
    assert links(db, '2') == links(db, '3') == {}
    # a summit found by its name stays the only one
    store(
        db,
        outing(
            '4',
            summit_name='Pic Test',
            elevation_max=2500,
            lon=6.5001,
            lat=45.5,
            **climbing,
        ),
    )
    assert set(links(db, '4')) == {('summit', world['test'])}


def test_the_nearest_of_several_close_waypoints_is_the_geom_match(db, world):
    # both Dôme Jumeau within 500 m of the point, one within 300 m of it (278 m)
    store(db, outing('1', places=(summit('Dome Jumeau', 3000, 6.7, 45.7025),)))
    found = links(db)
    assert set(found) == {('summit', world['twin_a'])}
    assert found[('summit', world['twin_a'])][1] == 'geom'
    # in the middle: both at 360 m, none within 300 m: no guess
    store(db, outing('1', places=(summit('Dome Jumeau', 3000, 6.7, 45.70325),)))
    assert links(db) == {}
    # near one of them only: the name and the place
    store(db, outing('1', places=(summit('Dome Jumeau', 3000, 6.7, 45.7068),)))
    assert [(k, v[1]) for k, v in links(db).items()] == [
        (('summit', world['twin_b']), 'name_geom')
    ]


def test_only_summits_passes_and_access_waypoints_not_redirected_ones(db, world):
    store(
        db,
        outing(
            '1',
            places=(
                summit('Pic Hut', 2500),  # a hut
                summit('Pic Parti', 2500),  # redirected
                HarvestedPlace('start', lon=6.5, lat=45.5),  # no parking there
            ),
        ),
    )
    assert links(db) == {}


def test_the_hints_of_an_outing_without_places_are_linked_too(db, world):
    # an adapter that gives no places: the summit hint (with the point when the
    # partner gave the summit), the point of a start
    store(
        db,
        outing(
            '1',
            summit_name='Pic Test',
            elevation_max=2500,
            lon=6.5,
            lat=45.5,
            geom_quality='summit',
        ),
        # no point: located by its name (`summit_match`), linked by it
        outing('2', summit_name='Col Test', elevation_max=2100),
        outing('3', lon=6.4005, lat=45.4, geom_quality='start'),
        # the point of a route is no start
        outing('4', lon=6.4005, lat=45.4, geom_quality='route'),
        outing('5'),
    )
    assert [(k, v[1]) for k, v in links(db, '1').items()] == [
        (('summit', world['test']), 'name_geom')
    ]
    assert links(db, '2') == {('summit', world['col']): (0, 'name', None)}
    assert [(k, v[1]) for k, v in links(db, '3').items()] == [
        (('start', world['parking']), 'geom')
    ]
    assert links(db, '4') == links(db, '5') == {}


def test_what_is_found_is_replaced_when_the_places_are_read_again(db, world):
    # a summit added later (the author completed the outing)
    store(db, outing('1', places=(summit('Pic Test', 2500),)))
    assert set(links(db)) == {('summit', world['test'])}
    store(db, outing('1', places=(summit('Pic Test', 2500), summit('Col Test', 2100))))
    assert {k: v[0] for k, v in links(db).items()} == {
        ('summit', world['test']): 0,
        ('summit', world['col']): 1,
    }
    # a summit removed: its link goes, the other one moves up
    store(db, outing('1', places=(summit('Col Test', 2100),)))
    assert {k: v[0] for k, v in links(db).items()} == {('summit', world['col']): 0}
    # no place any more (read, none): no link
    store(db, outing('1', places=()))
    assert links(db) == {}


def test_an_outing_whose_places_were_not_read_keeps_its_links(db, world):
    store(db, outing('1', places=(summit('Pic Test', 2500),)))
    # the outing is read again but says nothing of places (None, no hint): the
    # outing is updated, the links stay
    store(db, outing('1', title='Renamed'))
    assert set(links(db)) == {('summit', world['test'])}
    assert db.scalar(select(PartnerOuting.title)) == 'Renamed'


def test_a_topo_removed_clears_the_routes_not_a_run_without_routes(db, world):
    topo = (HarvestedRoute(external_id='12', title='Topo'),)
    store(db, outing('1', routes=topo))
    store(db, outing('1'))  # routes not read: kept
    db.expire_all()
    assert db.scalar(select(PartnerOuting.routes)) == [{'id': '12', 'title': 'Topo'}]
    store(db, outing('1', routes=()))  # read, none: cleared
    db.expire_all()
    assert db.scalar(select(PartnerOuting.routes)) == []


def test_a_batch_mixes_outings_whose_places_were_read_and_not(db, world):
    """Several outings in one call: the unread ones are left out of the replacing."""
    pic = (summit('Pic Test', 2500),)
    store(db, outing('1', places=pic), outing('2', places=pic), outing('3', places=pic))
    batch = (
        outing('1', places=(summit('Col Test', 2100),)),  # read: replaced
        outing('2'),  # places None, no hint: unknown, the links stay
        outing('3', places=()),  # read, none: the links go
        outing('4', places=pic),  # new
        outing('5', places=(summit('Unknown Peak', 3000),)),  # read, nothing found
    )
    store(db, *batch)
    assert set(links(db, '1')) == {('summit', world['col'])}
    assert set(links(db, '2')) == {('summit', world['test'])}
    assert links(db, '3') == {}
    assert set(links(db, '4')) == {('summit', world['test'])}
    assert links(db, '5') == {}
    # the same through link_waypoints: it counts the rows it wrote, per role
    assert link_waypoints(db, MemoryLookupCache(), batch) == Counter(summit=2)
    assert link_waypoints(db, MemoryLookupCache(), (outing('2'),)) == Counter()


def test_the_counts_are_the_rows_written(db, world):
    twice = (summit('Pic Test', 2500), summit('Pic Test', 2500), summit('Col Test'))
    store(db, outing('1', places=twice))
    # the second "Pic Test" is the same waypoint for the role: not a row
    assert {k: v[0] for k, v in links(db).items()} == {
        ('summit', world['test']): 0,
        ('summit', world['col']): 2,  # the rank among the places, gaps included
    }
    assert link_waypoints(
        db, MemoryLookupCache(), [outing('1', places=twice)]
    ) == Counter(summit=2)
    db.execute(
        PartnerOutingWaypoint.__table__.update()
        .where(PartnerOutingWaypoint.document_id == world['col'])
        .values(method='manual', position=9)
    )
    db.flush()
    # a found link that a manual one holds is not written, nor counted
    assert link_waypoints(
        db, MemoryLookupCache(), [outing('1', places=twice)]
    ) == Counter(summit=1)


def test_a_manual_link_is_never_replaced_nor_deleted(db, world):
    store(db, outing('1', places=(summit('Pic Test', 2500),)))
    outing_id = db.scalar(select(PartnerOuting.id))
    db.add(
        PartnerOutingWaypoint(
            outing_id=outing_id,
            document_id=world['col'],
            role='summit',
            position=3,
            method='manual',
        )
    )
    db.flush()
    # the places change: the found link is replaced, the manual one stays
    store(db, outing('1', places=(summit('Pic Test', 2300),)))
    found = links(db)
    assert found[('summit', world['col'])][:2] == (3, 'manual')
    assert set(found) == {('summit', world['col']), ('summit', world['test_far'])}
    # the same waypoint found for the role of a manual link: the manual wins
    store(db, outing('1', places=(summit('Col Test', 2100),)))
    assert links(db)[('summit', world['col'])][:2] == (3, 'manual')
    store(db, outing('1', places=()))
    assert set(links(db)) == {('summit', world['col'])}


def test_the_links_follow_the_outing_and_the_waypoint(db, world):
    store(db, outing('1', places=(summit('Pic Test', 2500),)))
    assert len(links(db)) == 1
    db.execute(PartnerOuting.__table__.delete())
    db.flush()
    assert db.scalars(select(PartnerOutingWaypoint)).all() == []


def test_an_outing_read_again_with_the_same_places_costs_no_scan(db, world):
    places = (
        summit('Pic Test', 2500, 6.5004, 45.5),
        summit('Pic Inconnu', 2500),  # a miss is cached too
        HarvestedPlace('start', lon=6.4005, lat=45.4),
        HarvestedPlace('start', lon=7.9, lat=44.0),  # no parking: cached as well
    )
    lookups = MemoryLookupCache()
    with (
        patch.object(
            waypoints_job, '_candidates', wraps=waypoints_job._candidates
        ) as scan,
        patch.object(waypoints_job, '_nearest', wraps=waypoints_job._nearest) as access,
    ):
        store(db, outing('1', places=places), lookups=lookups)
        first = links(db)
        assert (scan.call_count, access.call_count) == (1, 2)
        # the next run: the same places, the links are written again as they were
        store(
            db, outing('1', places=places), outing('2', places=places), lookups=lookups
        )
        assert (scan.call_count, access.call_count) == (1, 2)
        assert links(db) == first == links(db, '2')
        assert {k[0] for k in first} == {'summit', 'start'}
        # a place that changed (another altitude, another start point) is matched again
        store(
            db,
            outing(
                '1',
                places=(
                    summit('Pic Test', 2300),
                    HarvestedPlace('start', lon=6.4005, lat=45.4001),
                ),
            ),
            lookups=lookups,
        )
        assert (scan.call_count, access.call_count) == (2, 3)
        assert set(links(db)) == {
            ('summit', world['test_far']),
            ('start', world['parking']),
        }
