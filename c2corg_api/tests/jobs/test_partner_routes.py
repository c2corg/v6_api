"""The routes of the partner outings: `partner_routes`, their links, their matches."""

import datetime

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from c2corg_api.jobs import harvest_partner_outings as job
from c2corg_api.jobs.partner_routes import upsert_routes
from c2corg_api.models.area import Area
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.partner_outing import (
    PartnerOuting,
    PartnerOutingRoute,
    PartnerRoute,
)
from c2corg_api.partners import normalise
from c2corg_api.partners.adapter import SourceBlocked, SourceDown
from c2corg_api.partners.model import FetchResult, HarvestedRoute
from c2corg_api.partners.transport import HttpResponse
from c2corg_api.tests.jobs.test_harvest_partner_outings import (
    NOW,
    SETTINGS,
    make_adapter,
    only,
    outing,
    run,
    source_row,
)
from c2corg_api.tests.jobs.test_partner_locations_e2e import box


@pytest.fixture
def db(db_connection):
    """A session whose commits and rollbacks stay in the test's transaction."""
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


def route(external_id='r1', title='Summit, North face', **kwargs):
    return HarvestedRoute(external_id=external_id, title=title, **kwargs)


def store(db, outings, now=NOW):
    job.upsert_outings(db, outings, now)
    ids = upsert_routes(db, outings, now)
    db.flush()
    return ids


def routes_of(db, source='fake'):
    db.expire_all()
    return {
        r.external_id: r
        for r in db.scalars(select(PartnerRoute).where(PartnerRoute.source == source))
    }


def links(db, source='fake'):
    """Return {outing external id: [route external ids, by position]}."""
    rows = db.execute(
        select(PartnerOuting.external_id, PartnerRoute.external_id)
        .join(PartnerOutingRoute, PartnerOutingRoute.outing_id == PartnerOuting.id)
        .join(PartnerRoute, PartnerRoute.id == PartnerOutingRoute.route_id)
        .where(PartnerOuting.source == source)
        .order_by(PartnerOuting.external_id, PartnerOutingRoute.position)
    )
    result = {}
    for outing_id, route_id in rows:
        result.setdefault(outing_id, []).append(route_id)
    return result


def test_outings_share_a_route_and_merge_what_they_know(db):
    ids = store(
        db,
        [
            outing('1', routes=(route(url='https://fake.example/r/1', lang='fr'),)),
            outing(
                '2', activities=('hiking',), routes=(route('b'), route(), route('b'))
            ),
            outing('3'),  # no route
        ],
    )
    assert len(ids) == 2
    assert links(db) == {'1': ['r1'], '2': ['b', 'r1']}
    row = routes_of(db)['r1']
    # the title of the first sighting, the fields it lacks from the next ones
    assert (row.title, row.url, row.lang) == (
        'Summit, North face',
        'https://fake.example/r/1',
        'fr',
    )
    assert set(row.activities) == {'hiking', 'skitouring'}


def test_reupsert_keeps_what_the_new_sighting_lacks(db):
    full = route(
        url='https://fake.example/r/1',
        summit_name='Summit',
        elevation_max=3001,
        lon=6.5,
        lat=45.5,
        start_lon=6.4,
        start_lat=45.4,
        lang='fr',
    )
    store(db, [outing('1', routes=(full,))])
    first = routes_of(db)['r1']
    first_id, first_seen = first.id, first.first_seen_at
    later = NOW + datetime.timedelta(hours=1)
    store(
        db,
        [outing('2', activities=('hiking',), routes=(route(title='Renamed'),))],
        later,
    )
    row = routes_of(db)['r1']
    assert (row.id, row.first_seen_at, row.fetched_at) == (first_id, first_seen, later)
    assert (row.title, row.url, row.summit_name, row.elevation_max, row.lang) == (
        'Renamed',
        'https://fake.example/r/1',
        'Summit',
        3001,
        'fr',
    )
    assert row.geom_quality == 'summit'
    assert set(row.activities) == {'hiking', 'skitouring'}
    points = db.execute(
        select(
            func.ST_X(func.ST_Transform(PartnerRoute.geom, 4326)),
            func.ST_X(func.ST_Transform(PartnerRoute.start_geom, 4326)),
        ).where(PartnerRoute.id == first_id)
    ).one()
    assert [round(x, 3) for x in points] == [6.5, 6.4]
    assert links(db) == {'1': ['r1'], '2': ['r1']}


def test_links_follow_the_routes_of_the_outing_and_routes_are_kept(db):
    store(db, [outing('1', routes=(route('a'), route('b')))])
    store(db, [outing('1', routes=(route('c'),))])  # replaced
    store(db, [outing('1')])  # names none this run: kept
    assert links(db) == {'1': ['c']}
    # never purged: not with their outing, not with the retention of the outings
    db.execute(delete(PartnerOuting))
    job.purge_partner_outings(db, NOW, 1)
    assert links(db) == {} and set(routes_of(db)) == {'a', 'b', 'c'}


def test_same_route_id_in_two_sources_and_batches(db, monkeypatch):
    monkeypatch.setattr('c2corg_api.jobs.partner_routes.BATCH_SIZE', 2)
    store(
        db,
        [
            outing(str(i), source=s, routes=(route(f'r{i}'), route()))
            for i in range(3)
            for s in ('one', 'two')
        ],
    )
    assert set(routes_of(db, 'one')) == {'r0', 'r1', 'r2'}
    assert links(db, 'two')['2'] == ['r2', 'r1']
    assert upsert_routes(db, [outing('x')], NOW) == [] == upsert_routes(db, [], NOW)


def test_the_run_stores_the_routes_and_their_areas(db):
    area = Area(area_type='range', locales=[DocumentLocale(lang='fr', title='Zone')])
    area.geometry = DocumentGeometry(geom_detail=box(6.4, 45.4, 6.6, 45.6))
    db.add(area)
    db.flush()

    def fetch(ctx):
        return FetchResult(
            outings=[
                outing('1', routes=(route(lon=6.5, lat=45.5),)),
                outing(
                    '2',
                    routes=(route('r2', start_lon=6.5, start_lat=45.5), route('r3')),
                ),
            ]
        )

    run(db, make_adapter(fetch=fetch))
    assert source_row(db).status == 'ok'
    assert links(db) == {'1': ['r1'], '2': ['r2', 'r3']}
    rows = routes_of(db)
    # the area of the summit, else of the start; none without a point
    assert [rows[i].area_ids for i in ('r1', 'r2', 'r3')] == [
        [area.document_id]
    ] * 2 + [[]]


@pytest.mark.parametrize(
    ('args', 'kwargs', 'expected'),
    [
        ((' 12 ', '<b>Pic</b>  Nord'), {'url': ''}, ('12', 'Pic Nord', 'none', None)),
        ((None, 'Pic'), {}, None),
        (('12', ' '), {}, None),
        (('x' * 129, 'Pic'), {}, None),
        (
            ('1', 'Pic'),
            {'elevation_max': '9500', 'lon': 0, 'lat': 0},
            ('1', 'Pic', 'none', None),
        ),
        (
            ('1', 'Pic'),
            {'elevation_max': '2500', 'lon': 6.5, 'lat': 45.5},
            ('1', 'Pic', 'summit', 2500),
        ),
    ],
)
def test_normalise_route(args, kwargs, expected):
    found = normalise.route(*args, **kwargs)
    if expected is None:
        assert found is None
    else:
        assert (
            found.external_id,
            found.title,
            found.geom_quality,
            found.elevation_max,
        ) == expected


def test_fixture_mode_with_the_real_adapters_stores_their_routes(db, monkeypatch):
    monkeypatch.setattr(job, 'INITIAL_DAYS', 365)
    names = ('skitour', 'gulliver', 'bivouak', 'gipfelbuch')
    job.harvest_partner_outings(
        {**SETTINGS, **only(*names), 'partners.transport': 'fixtures'}, now=NOW
    )
    # (outings linked to a route, routes): the recordings carry few topos
    assert {n: (len(links(db, n)), len(routes_of(db, n))) for n in names} == {
        'skitour': (5, 7),
        'gulliver': (len(links(db, 'gulliver')), len(routes_of(db, 'gulliver'))),
        'bivouak': (2, 2),
        'gipfelbuch': (4, 4),
    }
    assert links(db, 'skitour')['188886'] == ['198', '812', '9136']
    assert routes_of(db, 'skitour')['215'].activities == ['skitouring']
    # the details phase read the recorded page of one route of each source
    bivouak = routes_of(db, 'bivouak')['4653']
    assert (bivouak.details_status, bivouak.elevation_max) == ('ok', 1410)
    assert routes_of(db, 'gipfelbuch')['4634'].details_status == 'ok'


def test_route_details_phase_reads_a_few_pages_and_retries(db):
    from c2corg_api.jobs.partner_route_details import (
        details_transport,
        harvest_route_details,
        per_run,
    )
    from c2corg_api.partners.sources.bivouak import BivouakAdapter
    from c2corg_api.partners.sources.gipfelbuch import GipfelbuchAdapter
    from c2corg_api.partners.sources.gulliver import GulliverAdapter

    settings = {'partners.transport': 'http', 'partners.route_details_per_run': '5'}
    assert per_run(settings, GipfelbuchAdapter) == 5
    assert per_run(settings, BivouakAdapter) == 2  # the site asks for 10 s
    assert per_run({'partners.route_details_per_run': '0'}, GipfelbuchAdapter) == 0
    assert details_transport(GulliverAdapter, settings) is None  # no page to read

    class Pages:
        rate = type('Rate', (), {'max_requests_per_run': 2})()

        def __init__(self, answers):
            self.answers, self.urls = answers, []

        def get(self, url):
            self.urls.append(url)
            status, body = self.answers.pop(0)
            return HttpResponse(status, {}, body.encode(), url)

    page = '<div id="map-container-inner" data-lat="46.5" data-lon="8.25"></div>'
    url = 'https://www.gipfelbuch.ch/routen/{}-x'
    routes = [
        route(str(i), 'Summit: Way', url=url.format(i), summit_name='Old')
        for i in (1, 2, 3)
    ] + [route('name:summit|1|way', 'No id')]
    store(db, [outing('1', source='gipfelbuch', routes=tuple(routes))])
    pages = Pages([(200, page), (404, '')])
    counts, read = harvest_route_details(db, GipfelbuchAdapter, pages, NOW)
    # two pages a run, the routes with an id of the site only
    assert counts == {'ok': 1, 'failed': 0, 'invalid': 1} and len(read) == 1
    rows = routes_of(db, 'gipfelbuch')
    assert (rows['1'].details_status, rows['1'].geom_quality) == ('ok', 'summit')
    assert rows['2'].details_status == 'invalid'
    assert rows['3'].details_status is None and rows['name:summit|1|way'].url is None
    # a failing site: tried again later, a block stops the phase
    for hours, error in ((0, SourceDown('503')), (3, SourceBlocked('403'))):
        pages = Pages([])
        pages.get = lambda u, error=error: (_ for _ in ()).throw(error)
        counts, _ = harvest_route_details(
            db, GipfelbuchAdapter, pages, NOW + datetime.timedelta(hours=hours)
        )
        assert counts['failed'] == 1  # stopped at the first
    assert routes_of(db, 'gipfelbuch')['3'].details_status == 'failed'
    later = NOW + datetime.timedelta(hours=10)
    assert (
        harvest_route_details(db, GipfelbuchAdapter, Pages([(200, page)]), later)[0][
            'ok'
        ]
        == 1
    )
