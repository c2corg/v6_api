"""The gulliver.it adapter, on the real recording (2026-11-27) and on edge cases.

`fixtures/gulliver/` is a recording of pages of the site (texts redacted, authors
pseudonymised); `fixtures/gulliver_synthetic/` holds hand-written edge cases in
the same format.
"""

import dataclasses
import datetime
import json
import re
import shutil
from collections import Counter
from pathlib import Path

import pytest

from c2corg_api.partners import contract, htmlparse, normalise
from c2corg_api.partners.adapter import ParseError, SourceBlocked, SourceDown
from c2corg_api.partners.lookups import MemoryLookupCache
from c2corg_api.partners.model import FetchContext, HarvestedOuting, HarvestedRoute
from c2corg_api.partners.sources import REGISTRY, gulliver
from c2corg_api.partners.sources.gulliver import (
    ROUTE_VERSION,
    GulliverAdapter,
    exposures,
    extract_fragment,
    extract_report,
    extract_route,
    front_page_reports,
    gpx_url,
    raw_grade,
    route_facts,
    title_from_slug,
)
from c2corg_api.partners.transport import FixtureTransport, HttpResponse

FIXTURES = Path(__file__).parent / 'fixtures'
SITE = 'https://www.gulliver.it'
FRONT = 'https://www.gulliver.it/wp-json/gulliver/front_page/comments'
# `record` asked for 7 days back: the same requests come again from this day
SINCE = datetime.date(2026, 11, 20)
NOW = datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.UTC)


class Spy:
    """Wraps a transport and records the requests."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    @property
    def request_count(self):
        return self.inner.request_count

    def get(self, url, *, params=None, headers=None):
        self.calls.append((url, dict(params or {})))
        return self.inner.get(url, params=params, headers=headers)

    def reports(self):
        """The ids of the report pages asked for, in order."""
        return [
            u.rstrip('/').rsplit('/', 1)[1]
            for u, _ in self.calls
            if re.search(r'/\d{4}/\d\d/\d\d/\d+/$', u)
        ]

    def routes(self):
        """The slugs of the route pages asked for, in order."""
        return [
            u.rstrip('/').rsplit('/', 1)[1]
            for u, _ in self.calls
            if re.search(r'/itinerari/[^/]+/$', u)
        ]

    def sortings(self):
        return [p['sorting'] for u, p in self.calls if u == FRONT]


class Canned:
    """A transport that answers the same response to everything."""

    request_count = 0

    def __init__(self, status=200, body=b'', content_type='application/json'):
        self.response = HttpResponse(
            status, {'Content-Type': content_type}, body, 'https://x'
        )

    def get(self, url, *, params=None, headers=None):
        return self.response


# 350645 is dated 2026-11-27 by the front page of the recording and 2026-11-26 by
# the link of its own page (a corrected date): the site answers both links
PAGE_DATE, LISTED_DATE = '/2026/11/26/350645/', '/2026/11/27/350645/'


class Recording(FixtureTransport):
    def get(self, url, *, params=None, headers=None):
        url = url.replace(PAGE_DATE, LISTED_DATE)
        return super().get(url, params=params, headers=headers)


def transport(directory='gulliver', root=FIXTURES):
    return Recording(root, directory, GulliverAdapter.rate)


def run(inner=None, lookups=None, since=SINCE, now=NOW, cursor=None):
    lookups = lookups if lookups is not None else MemoryLookupCache()
    spy = Spy(inner if inner is not None else transport())
    ctx = FetchContext(
        since=since,
        now=now,
        cursor=cursor,
        transport=spy,
        lookups=lookups,
        secrets={},
    )
    return GulliverAdapter().fetch(ctx), spy, lookups


def synthetic(**kwargs):
    return run(transport('gulliver_synthetic'), **kwargs)


def by_id(result):
    return {o.external_id: o for o in result.outings}


def edited_copy(tmp_path, change, directory='gulliver'):
    """A copy of a fixture directory, its manifest entries edited by `change`."""
    shutil.copytree(FIXTURES / directory, tmp_path / 'gulliver')
    manifest_path = tmp_path / 'gulliver' / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    for entry in manifest['entries']:
        change(entry)
    manifest_path.write_text(json.dumps(manifest))
    return FixtureTransport(tmp_path, 'gulliver', GulliverAdapter.rate)


def test_registered():
    assert REGISTRY['gulliver'] is GulliverAdapter
    assert GulliverAdapter.name == 'gulliver'
    assert GulliverAdapter.site_name == 'gulliver.it'
    assert GulliverAdapter.site_url == 'https://www.gulliver.it'
    assert GulliverAdapter.required_secrets == ()
    rate = GulliverAdapter.rate
    assert (rate.min_interval_s, rate.max_requests_per_run, rate.timeout_s) == (
        2.0,
        112,
        20,
    )
    # the budget of a run holds every request the adapter may make
    assert rate.max_requests_per_run >= (
        len(gulliver.FRONT_PAGE_SORTINGS)
        + gulliver.MAX_REPORT_FETCHES
        + gulliver.MAX_ROUTE_FETCHES
    )


def test_manifests():
    real = json.loads((FIXTURES / 'gulliver' / 'manifest.json').read_text())
    assert real['synthetic'] is False
    assert real['recorded_at'] == '2026-11-27'
    fake = json.loads((FIXTURES / 'gulliver_synthetic' / 'manifest.json').read_text())
    assert fake['synthetic'] is True
    assert fake['note'].startswith('SYNTHETIC EDGE CASES')


# -- the real recording --------------------------------------------------------


def test_fetch_counters():
    result, spy, lookups = run()
    assert len(result.outings) == 40
    assert result.item_errors == 0
    assert result.skipped == Counter(
        {
            'route_lookup_deferred': 8,  # over the 30 route requests of a run
        }
    )
    # every report read is due for re-readings
    assert sorted(result.cursor['rereads']) == sorted(
        o.external_id for o in result.outings
    )
    assert spy.sortings() == ['id', 'date']
    assert len(spy.reports()) == 40
    assert spy.reports() == sorted(spy.reports(), key=int, reverse=True)
    assert len(spy.routes()) == gulliver.MAX_ROUTE_FETCHES
    assert spy.request_count == 2 + 40 + 30
    assert all(isinstance(o, HarvestedOuting) for o in result.outings)


def test_ski_routes_are_looked_up_first():
    result, _, _ = run()
    ski = [o for o in result.outings if 'skitouring' in o.activities]
    assert ski and all(o.geom_quality == 'start' for o in ski)


def test_skimo_outing_with_coordinates_and_grade():
    outing = by_id(run()[0])['350645']
    assert outing == HarvestedOuting(
        source='gulliver',
        external_id='350645',
        # as its page says, not as the front page lists it (`LISTED_DATE`)
        url='https://www.gulliver.it/itinerari/cialma-la-o-punta-cia-da-carello/2026/11/26/350645/',
        title='Cialma (la) o Punta Cia da Carello',
        date=datetime.date(2026, 11, 26),
        activities=('skitouring',),
        author='user1',
        lang='it',
        region='Piemonte - TO',
        country='IT',
        source_activity='skimo',
        ski_rating_min='1.1',
        ski_rating_max='2.3',
        rating_raw='MS',
        rating_system='blachere',
        steep=False,
        elevation_max=2196,
        height_diff_up=795,
        orientations=('E',),
        snow=None,
        gpx_url=None,
        texts={
            'narrative': '[text 195 chars] [text 58 chars] [text 189 chars]',
            'access': '[text 41 chars]',
            'conditions': '[text 20 chars]',
            'snow': 'top: [text 17 chars]; bottom: [text 17 chars]',
            'equipment': '[text 14 chars]',
        },
        lon=7.4327981865082,
        lat=45.408935770533,
        geom_quality='start',
        # the route of the report (`postid-<id>` of its page)
        routes=(
            HarvestedRoute(
                external_id='10191',
                title='Cialma (la) o Punta Cia da Carello',
                url='https://www.gulliver.it/itinerari/cialma-la-o-punta-cia-da-carello/',
                facts={
                    'elevation_min': 1401,
                    'elevation_max': 2196,
                    'height_diff_up': 795,
                    'orientations': ['E'],
                    'ski_rating_min': '1.1',
                    'ski_rating': '2.3',
                    'grades_raw': {'grade_skimo': 'MS'},
                    'start': {
                        'name': 'Carello',
                        'elevation': 1401,
                        'lon': 7.4328,
                        'lat': 45.40894,
                    },
                },
            ),
        ),
    )


def test_summit_is_the_head_of_the_title_put_right():
    outings = by_id(run()[0])
    assert outings['350643'].title == 'Pierre (Pointe de la) da Pila'
    assert (outings['350643'].summit_name, outings['350643'].elevation_max) == (
        'Pointe de la Pierre',
        2653,
    )
    # "(la)" is no generic word of a summit
    assert outings['350645'].summit_name is None


def test_snow_line():
    assert by_id(run()[0])['350625'].snow == {'line_m': 1500}


def test_an_os_grade_is_steep():
    outing = by_id(run()[0])['350634']
    assert outing.rating_raw == 'OS'
    assert outing.steep is True


def test_cached_reports_are_not_asked_again():
    lookups = MemoryLookupCache()
    first, spy, _ = run(lookups=lookups)
    second, spy, _ = run(lookups=lookups)
    assert spy.reports() == []
    assert set(by_id(first)) == set(by_id(second))


def test_gpx_links():
    outings = run()[0].outings
    links = [o.gpx_url for o in outings if o.gpx_url]
    assert len(links) == 7
    assert all(
        link.startswith('https://www.gulliver.it/wp-content/uploads/')
        and link.endswith('.gpx')
        for link in links
    )


def test_report_without_route_page(monkeypatch):
    monkeypatch.setattr(gulliver, 'MAX_ROUTE_FETCHES', 0)
    outing = by_id(run()[0])['350553']  # its route is not looked up
    # the report page names it anyway, with its region
    assert outing.title == 'Servaz (Lago) da Veulla'
    assert outing.region == "Valle d'Aosta - AO"
    assert outing.geom_quality == 'none'


def test_route_lookups_are_cached():
    lookups = MemoryLookupCache()
    _, spy, _ = run(lookups=lookups)
    route = lookups.get('route:88735')
    assert route['v'] == ROUTE_VERSION
    assert route['title'] == 'Anges (Sommet des), Fort du Gondran da Montgenèvre'
    assert route['region'] == "Provence-Alpes-Côte d'Azur (FR)"
    assert route['district'] == 'Hautes-Alpes'
    assert (route['alt_top'], route['drop']) == (2455, 605)
    assert (route['exposure'], route['grade_skimo']) == ('Nord-Est', 'MS')
    _, again, _ = run(lookups=lookups)
    assert not set(again.routes()) & set(spy.routes())


# the routes of every activity, recorded live (`route_id*.html`)
ROUTE_FACTS = {
    # mountain bike: the Italian MTB scales stay as written
    '508114': (
        {
            'elevation_min': 350,
            'elevation_max': 1176,
            'height_diff_up': 1287,
            'route_length': 34000,
            'orientations': ['S'],
            'grades_raw': {
                'grade_mtb_up': 'MC+',
                'grade_mtb_down': 'BC',
                'grade_mtb_single': 'S0',
            },
            'start': {
                'name': 'Villardora',
                'elevation': 350,
                'lon': 7.4062,
                'lat': 45.1593,
            },
        },
        'MC+/BC/S0',
    ),
    '168693': (
        {
            'elevation_min': 1440,
            'elevation_max': 2408,
            'height_diff_up': 1100,
            'orientations': ['S'],
            'grades_raw': {'grade_hike': 'EE'},
            'start': {
                'name': 'Prato del Rio',
                'elevation': 1440,
                'lon': 7.2674,
                'lat': 45.15508,
            },
        },
        'EE',
    ),
    # multi-pitch climb: grades of c2c's scale, one altitude (no top)
    '468311': (
        {
            'height_diff_access': 150,
            'route_length': 200,
            'orientations': ['S'],
            'rock_free_rating': '6a',
            'rock_required_rating': '5c',
            'grades_raw': {'grade_climb_max': '6a', 'grade_climb_req': '5c'},
            'start': {
                'name': 'Berghe',
                'elevation': 1100,
                'lon': 7.56425,
                'lat': 44.02809,
            },
        },
        '6a',
    ),
    '829944': (
        {
            'elevation_min': 1250,
            'elevation_max': 1978,
            'height_diff_up': 465,
            'orientations': ['N'],
            'global_rating': 'TD+',
            'grades_raw': {'grade_mountain': 'TD+'},
            'start': {
                'name': "Conca dell'Alben",
                'elevation': 1250,
                'lon': 9.77613,
                'lat': 45.88301,
            },
        },
        'TD+',
    ),
    # a via ferrata: `alt_top` is 0 (unknown), not an elevation of 0 m
    '207814': (
        {
            'height_diff_access': 250,
            'route_length': 400,
            'orientations': ['S'],
            'global_rating': 'AD',
            'grades_raw': {'grade_ferrata': 'AD'},
            'start': {
                'name': 'Briançon',
                'elevation': 1580,
                'lon': 6.64533,
                'lat': 44.90147,
            },
        },
        'AD',
    ),
    '938659': (
        {
            'height_diff_access': 2,
            'route_length': 15,
            'orientations': ['N'],
            'engagement_rating': 'I',
            'ice_rating': '1',
            'mixed_rating': 'M7',
            'grades_raw': {
                'grade_iceclimb': '1',
                'grade_iceclimb_mixte': 'M7',
                'grade_engage': 'I',
            },
            'start': {
                'name': 'Pont Canavese',
                'elevation': 400,
                'lon': 7.59876,
                'lat': 45.41776,
            },
        },
        '1/M7',
    ),
    # a ride that ends below its start: the lowest is the min
    # steep skiing: the second "Esposizione" is the ski exposure, not read
    '572412': (
        {
            'elevation_min': 1678,
            'elevation_max': 2940,
            'height_diff_up': 1270,
            'orientations': ['E'],
            'grades_raw': {'grade_skisteep': '4.1', 'grade_engage': 'I'},
            'engagement_rating': 'I',
        },
        None,
    ),
    '795484': (
        {
            'elevation_min': 5,
            'elevation_max': 10,
            'height_diff_up': 30,
            'route_length': 45000,
            'orientations': ['S'],
            'start': {
                'name': 'Imperia',
                'elevation': 10,
                'lon': 8.03935,
                'lat': 43.88973,
            },
        },
        None,
    ),
}


@pytest.mark.parametrize('route_id', sorted(ROUTE_FACTS))
def test_route_facts_of_every_activity(route_id):
    page = (FIXTURES / 'gulliver' / f'route_id{route_id}.html').read_text()
    route = extract_route(page, route_id)
    facts, grade = ROUTE_FACTS[route_id]
    found = normalise.route_facts(route_facts(route))
    if route_id == '572412':
        found.pop('start')
    assert found == facts
    assert raw_grade(route) == grade


def test_a_route_cached_before_the_facts_is_read_again():
    lookups = MemoryLookupCache()
    run(lookups=lookups)
    lookups.put('route:88735', {'title': 'old', 'alt_top': 1, 'drop': 1})
    result, spy, _ = run(lookups=lookups)
    assert any('gondran' in slug for slug in spy.routes())
    assert lookups.get('route:88735')['v'] == ROUTE_VERSION
    outing = next(o for o in result.outings if o.routes[0].external_id == '88735')
    assert outing.routes[0].facts['elevation_max'] == 2455


def test_a_stale_cached_route_is_used_when_the_budget_is_spent(monkeypatch):
    monkeypatch.setattr(gulliver, 'MAX_ROUTE_FETCHES', 0)
    lookups = MemoryLookupCache()
    stale = {'title': 'Old title', 'alt_top': 1234, 'drop': 321, 'exposure': 'Nord'}
    lookups.put('route:88735', stale)
    result = run(lookups=lookups)[0]
    outing = next(o for o in result.outings if o.routes[0].external_id == '88735')
    assert (outing.elevation_max, outing.height_diff_up) == (1234, 321)
    assert outing.routes[0].facts is None  # nothing to say yet: the stored ones stay


def test_french_region_gives_the_country():
    outings = [o for o in run()[0].outings if o.region and '(FR)' in o.region]
    assert outings and all(o.country == 'FR' for o in outings)


def test_reports_before_the_floor_are_not_read():
    result, spy, _ = run(since=datetime.date(2026, 12, 2))
    assert all(o.date >= datetime.date(2026, 11, 25) for o in result.outings)
    assert len(spy.reports()) == len(result.outings)


# -- the synthetic edge cases ---------------------------------------------------


def test_synthetic_counters():
    result, spy, _ = synthetic()
    assert sorted(by_id(result)) == ['900001', '900002', '900003', '900007', '900010']
    assert result.item_errors == 1  # a page that is not the report
    assert result.skipped == Counter(
        {
            'too_old': 1,  # a front page link of October
            'report_lookup_empty': 1,  # a removed report
            'route_empty': 0,
            'unmapped_activity:skinord': 1,
            'lookup_failed': 1,  # a route answers 503
            'route_lookup_deferred': 2,  # the removed route and the failing one
        }
    )


def test_synthetic_steep_route_and_exposure():
    outing = by_id(synthetic()[0])['900001']
    assert outing.title == 'Canale – Nord del Test'
    assert (outing.ski_rating_min, outing.rating_system) == ('4.3', 'c2c_ski')
    assert outing.steep is True
    assert outing.orientations == ('NW',)
    assert outing.snow == {'line_m': 1800}
    assert outing.texts == {
        'narrative': '[text 120 chars]',
        'snow': 'top: [text 9 chars]',
    }


def test_synthetic_removed_route_and_unsafe_gpx_links():
    result, _, _ = synthetic()
    outings = by_id(result)
    removed = outings['900002']
    assert removed.title == 'Cima di prova da test'
    assert removed.geom_quality == 'none'
    assert removed.gpx_url is None  # http
    elsewhere = outings['900003']
    assert elsewhere.gpx_url is None  # not on gulliver.it
    assert elsewhere.orientations == ()  # Varie
    assert elsewhere.geom_quality == 'none'  # (0, 0)
    assert elsewhere.snow is None  # 'abc'
    assert elsewhere.country == 'FR'


def test_synthetic_failing_route_keeps_the_outing():
    outing = by_id(synthetic()[0])['900007']
    assert outing.activities == ('mountain_biking',)
    assert outing.geom_quality == 'none'


def test_synthetic_report_with_a_track():
    outing = by_id(synthetic()[0])['900010']
    assert outing.gpx_url == (
        'https://www.gulliver.it/wp-content/uploads/2026/11/solo-qui.gpx'
    )


def test_removed_report_is_cached():
    lookups = MemoryLookupCache()
    synthetic(lookups=lookups)
    assert lookups.get('report:900012') == {'id': None}
    _, spy, _ = synthetic(lookups=lookups)
    assert spy.reports() == ['900005']  # the broken page is asked again


def test_report_budget(monkeypatch):
    monkeypatch.setattr(gulliver, 'MAX_REPORT_FETCHES', 1)
    result, spy, _ = synthetic()
    assert spy.reports() == ['900012']  # newest first
    assert result.skipped['report_lookup_deferred'] == 7


def test_route_budget(monkeypatch):
    monkeypatch.setattr(gulliver, 'MAX_ROUTE_FETCHES', 1)
    _, spy, _ = synthetic()
    # the route of the ski reports first
    assert spy.routes() == ['canale-del-test']


# -- failures -----------------------------------------------------------------


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        ({'status': 503}, SourceDown),
        ({'status': 404}, ParseError),
        ({'file': 'comments_sortingid.json', 'status': 403}, SourceBlocked),
    ],
)
def test_front_page_failure(tmp_path, change, error):
    def broken(entry):
        if entry['url'] == FRONT:
            entry.update(change)

    with pytest.raises(error):
        run(edited_copy(tmp_path, broken))


def test_challenge_on_a_report_page_is_blocked(tmp_path):
    def challenge(entry):
        if entry['url'].endswith('/350645/'):
            entry.update(
                status=403, file='challenge_403.html', content_type='text/html'
            )

    with pytest.raises(SourceBlocked):
        run(edited_copy(tmp_path, challenge))


def test_challenge_fixture_is_a_cloudflare_page():
    body = (FIXTURES / 'gulliver' / 'challenge_403.html').read_text()
    assert 'Just a moment...' in body


@pytest.mark.parametrize(
    'inner',
    [
        Canned(body=b'<html>'),
        Canned(body=b'"text"'),
        Canned(body=b'{"content": ""}'),  # no report link: the markup changed
        Canned(status=404, body=b'{}'),
    ],
)
def test_unexpected_front_page_is_a_parse_error(inner):
    with pytest.raises(ParseError):
        run(inner)


# -- helpers ------------------------------------------------------------------


def test_title_from_slug():
    assert (
        title_from_slug(
            'https://www.gulliver.it/itinerari/cima-bianca-da-cheneil/2026/11/26/350636/'
        )
        == 'Cima bianca da cheneil'
    )
    assert title_from_slug('https://www.gulliver.it/itinerari/punta_x/') == 'Punta x'
    assert title_from_slug('https://www.gulliver.it/itinerari/') == ''
    assert title_from_slug(None) == ''


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('Nord', ('N',)),
        ('Nord-Est', ('NE',)),
        ('Sud - Ovest', ('SW',)),
        ('nord-ovest', ('NW',)),
        ('Est, Sud-Est', ('E', 'SE')),
        ('Nord e Est', ('N', 'E')),
        ('Varie', ()),
        ('Tutte', ()),
        ('NE', ('NE',)),
        ('', ()),
        (None, ()),
    ],
)
def test_exposures(raw, expected):
    assert exposures(raw) == expected


@pytest.mark.parametrize(
    ('url', 'expected'),
    [
        ('https://www.gulliver.it/wp-content/uploads/2026/11/a.gpx', True),
        ('https://gulliver.it/wp-content/uploads/a.GPX', True),
        ('http://www.gulliver.it/a.gpx', False),
        ('https://www.gulliver.it.evil.example/a.gpx', False),
        ('https://user@www.gulliver.it/a.gpx', False),
        ('https://www.gulliver.it:8443/a.gpx', False),
        ('https://www.gulliver.it/a.jpg', False),
        ('https://www.gulliver.it/' + 'a' * 500 + '.gpx', False),
        ('https://www.gulliver.it:bad/a.gpx', False),
        (None, False),
    ],
)
def test_gpx_url(url, expected):
    assert (gpx_url(url) is not None) is expected


def test_extract_route_of_something_else():
    assert extract_route('<html></html>') is None
    page = (FIXTURES / 'gulliver' / 'route_id508114.html').read_text()
    assert extract_route(page, '1') is None


def test_the_lowest_climbing_grade():
    # no recorded page has one
    page = (
        '<html><body class="postid-7"><h1>Col</h1><div class="sidebar-content">'
        '<dl><dt>Grado minimo</dt><dd>5a</dd></dl></div></body></html>'
    )
    assert extract_route(page, '7')['data']['grade_climb_min'] == '5a'


def test_a_report_alone_says_what_its_page_says():
    checked = 0
    for path in (FIXTURES / 'gulliver').glob('[0-9]*.html'):
        page = path.read_text()
        url = next(
            u
            for u in re.findall(r'href="(https://www\.gulliver\.it/[^"]+)"', page)
            if u.endswith(f'/{path.stem}/')
        )
        whole = extract_report(page, url)
        # a recording drops the id of the block, a live answer has it
        alone = extract_fragment(
            page.replace(
                '<div class="comment-content">',
                f'<div class="comment-content" data-id="{path.stem}">',
            ),
            path.stem,
        )
        assert alone == {key: whole[key] for key in ('gpx_url', 'snow_alt', 'texts')}
        checked += 1
    assert checked > 20
    with pytest.raises(ValueError, match='not the text'):
        extract_fragment(page, '1')


def test_front_page_reports():
    html = (
        '<a class="btn-ghost" href="https://www.gulliver.it/itinerari/x/2026/11/26/7/">'
        'a</a><a class="btn-ghost" href="https://www.gulliver.it/itinerari/x/2026/13/26/8/">'
        'b</a><a class="other" href="https://www.gulliver.it/itinerari/x/2026/11/26/9/">'
        'c</a><a class="btn-ghost" href="https://www.gulliver.it/itinerari/x/2026/11/26/7/">'
    )
    assert front_page_reports({'content': html}) == [
        ('7', datetime.date(2026, 11, 26), f'{SITE}/itinerari/x/2026/11/26/7/')
    ]
    with pytest.raises(ValueError):
        front_page_reports([])


def test_routes_of_the_fixtures():
    outings = run()[0].outings
    # every report names its route; several reports follow the same one
    assert all(len(o.routes) == 1 for o in outings)
    assert len({o.routes[0].external_id for o in outings}) < len(outings)
    for o in outings:
        route = o.routes[0]
        assert route.url and o.url.startswith(route.url)


def test_route_url_cannot_be_built_from_the_id():
    # a WordPress post id: the page is the one derived from the link of a report,
    # stored with the outing
    assert gulliver.GulliverAdapter.route_url('10191') is None


def test_route_page():
    assert (
        gulliver.route_page(
            'https://www.gulliver.it/itinerari/cima-bianca/2026/11/26/350636/'
        )
        == 'https://www.gulliver.it/itinerari/cima-bianca/'
    )
    for link in (
        'https://www.gulliver.it/itinerari/2026/11/26/350636/',
        'https://www.gulliver.it/itinerari/cima-bianca/',
        'https://example.org/itinerari/cima-bianca/2026/11/26/350636/',
        None,
    ):
        assert gulliver.route_page(link) is None


# -- the re-readings -----------------------------------------------------------


class Altered:
    """The recording, with the page of one report changed or gone."""

    def __init__(self, report_id, change):
        self.inner = transport()
        self.report_id, self.change = report_id, change

    @property
    def request_count(self):
        return self.inner.request_count

    def get(self, url, *, params=None, headers=None):
        response = self.inner.get(url, params=params, headers=headers)
        if url.endswith(f'/{self.report_id}/'):
            return self.change(response)
        return response


def later(days):
    return NOW + datetime.timedelta(days=days)


def first_run():
    """A run, then every route known (the recording has only a few pages)."""
    first, spy, lookups = run()
    for report_id in first.cursor['rereads']:
        key = f'route:{lookups.get(f"report:{report_id}")["route_id"]}'
        if lookups.get(key) is None:
            lookups.put(key, {'v': ROUTE_VERSION, 'empty': True})
    return first, spy, lookups


def test_a_report_is_read_again_four_times():
    first, spy, lookups = first_run()
    read = spy.reports()
    assert sorted(first.cursor['rereads']) == sorted(read)

    cursor = first.cursor
    for days, due in [
        (1, False),
        (1.6, True),
        (2, False),
        (3.1, True),
        (7.9, False),
        (8.1, True),
        (24, False),
        (25.1, True),
        (60, False),
    ]:
        result, spy, _ = run(lookups=lookups, now=later(days), cursor=cursor)
        assert sorted(spy.reports()) == (sorted(read) if due else []), days
        assert result.item_errors == 0
        cursor = result.cursor
    assert cursor is None


def test_re_readings_missed_in_an_outage_are_one():
    first, _, lookups = first_run()
    result, spy, _ = run(lookups=lookups, now=later(9), cursor=first.cursor)
    assert len(spy.reports()) == len(set(spy.reports())) == len(first.cursor['rereads'])
    assert {entry[1] for entry in result.cursor['rereads'].values()} == {3}


def test_an_edit_is_picked_up_after_the_report_left_the_front_page():
    first, _, lookups = first_run()
    report = next(o for o in first.outings if o.texts and 'narrative' in o.texts)
    report_id = report.external_id

    def edit(response):
        body = response.body.replace(b'[text ', b'[edited text ')
        return dataclasses.replace(response, body=body)

    # a floor past every report of the lists: only the re-reading brings it
    result, _, _ = run(
        inner=Altered(report_id, edit),
        lookups=lookups,
        since=datetime.date(2027, 1, 1),
        now=later(1.6),
        cursor=first.cursor,
    )
    outing = next(o for o in result.outings if o.external_id == report_id)
    assert outing.texts['narrative'].startswith('[edited text ')
    assert [o.external_id for o in result.outings].count(report_id) == 1
    assert lookups.get(f'report:{report_id}')['texts'] == outing.texts


@pytest.mark.parametrize(
    ('status', 'body', 'errors', 'kept'),
    [(404, b'', 0, False), (200, b'<html></html>', 1, True)],
)
def test_a_re_reading_that_finds_no_report(status, body, errors, kept):
    first, _, lookups = first_run()
    report_id = max(first.cursor['rereads'], key=int)

    def gone(response):
        return dataclasses.replace(response, status=status, body=body)

    result, _, _ = run(
        inner=Altered(report_id, gone),
        lookups=lookups,
        now=later(1.6),
        cursor=first.cursor,
    )
    assert result.item_errors == errors
    # removed: forgotten; unreadable: left until the next due date
    assert (report_id in result.cursor['rereads']) is kept
    if kept:
        assert result.cursor['rereads'][report_id][1] == 1


def test_a_re_reading_without_its_route_page_is_not_applied_nor_repeated():
    first, _, lookups = first_run()
    report_id = max(first.cursor['rereads'], key=int)
    report = lookups.get(f'report:{report_id}')
    # its route left the cache, and its page now fails
    del lookups._data[f'route:{report["route_id"]}']
    slug = report['permalink'].split('/itinerari/')[1].split('/')[0]

    def broken(response):
        return dataclasses.replace(response, status=404, body=b'')

    since = datetime.date(2027, 1, 1)
    result, spy, _ = run(
        inner=Altered(slug, broken),
        lookups=lookups,
        since=since,
        now=later(1.6),
        cursor=first.cursor,
    )
    assert report_id in spy.reports()
    assert slug in spy.routes()
    assert report_id not in {o.external_id for o in result.outings}
    assert result.cursor['rereads'][report_id][1] == 1

    _, spy, _ = run(lookups=lookups, since=since, now=later(1.7), cursor=result.cursor)
    assert spy.reports() == []


def test_a_re_reading_takes_the_corrected_date_of_the_page():
    first, _, lookups = first_run()
    report_id = max(first.cursor['rereads'], key=int)
    before = by_id(first)[report_id]
    date = before.date - datetime.timedelta(days=3)
    old = f'/{before.date:%Y/%m/%d}/{report_id}/'
    new = f'/{date:%Y/%m/%d}/{report_id}/'
    url = before.url.replace(old, new)
    assert url != before.url

    def corrected(response):
        body = response.body.replace(old.encode(), new.encode())
        return dataclasses.replace(response, body=body)

    # asked by its old link, which still answers
    result, spy, _ = run(
        inner=Altered(report_id, corrected),
        lookups=lookups,
        now=later(1.6),
        cursor=first.cursor,
    )
    assert report_id in spy.reports()
    outing = by_id(result)[report_id]
    assert (outing.date, outing.url) == (date, url)
    assert result.cursor['rereads'][report_id][2] == url

    # the front page still lists the old link: the page read is what counts
    result, spy, _ = run(lookups=lookups, now=later(1.7), cursor=result.cursor)
    assert spy.reports() == []
    outing = by_id(result)[report_id]
    assert (outing.date, outing.url) == (date, url)


def test_a_report_page_linking_to_another_site_is_refused():
    page = (FIXTURES / 'gulliver' / '350592.html').read_text()
    url = f'{SITE}/itinerari/montecrestese-giro-delle-frazioni-di/2026/11/21/350592/'
    assert extract_report(page, url)['permalink'] == url
    elsewhere = page.replace(
        f'href="{url}"', 'href="https://x.example/2026/11/21/350592/"'
    )
    assert elsewhere != page
    with pytest.raises(ValueError, match='not the page'):
        extract_report(elsewhere, url)


def test_reports_read_by_a_blocked_run_are_read_again():
    third = run()[1].reports()[2]

    def blocked(response):
        raise SourceBlocked('HTTP 429')

    lookups = MemoryLookupCache()
    with pytest.raises(SourceBlocked):
        run(inner=Altered(third, blocked), lookups=lookups)

    result, spy, _ = run(lookups=lookups, now=later(0.1))
    read = run()[1].reports()[:3]
    assert not set(read[:2]) & set(spy.reports())  # kept in the lookups
    for report_id, age in zip(read, (0, 0, 0.1), strict=True):
        first_read, done, url = result.cursor['rereads'][report_id]
        assert (first_read, done) == (int(later(age).timestamp()), 0)
        assert url == by_id(result)[report_id].url


def test_a_report_read_again_can_still_be_scheduled_anew():
    first, _, lookups = first_run()
    again, _, _ = run(lookups=lookups, now=later(1.6), cursor=first.cursor)
    assert {entry[1] for entry in again.cursor['rereads'].values()} == {1}
    # the cursor lost: the time of the first reading is still in the lookups
    result, _, _ = run(lookups=lookups, now=later(1.7))
    assert {entry[0] for entry in result.cursor['rereads'].values()} == {
        int(NOW.timestamp())
    }


def test_a_report_whose_re_readings_are_done_is_not_scheduled_again():
    first, _, lookups = first_run()
    last, spy, _ = run(lookups=lookups, now=later(25.1), cursor=first.cursor)
    assert spy.reports() and last.cursor is None
    # still listed
    result, spy, _ = run(lookups=lookups, now=later(25.2), cursor=last.cursor)
    assert result.outings and spy.reports() == []
    assert result.cursor is None


def test_a_report_cached_without_its_first_reading_is_not_scheduled():
    first, _, lookups = first_run()
    for report_id in first.cursor['rereads']:
        report = lookups.get(f'report:{report_id}')
        del report['first_read']
        lookups.put(f'report:{report_id}', report)
    result, spy, _ = run(lookups=lookups, now=later(1.6))
    assert result.outings and spy.reports() == []
    assert result.cursor is None


# -- a text holding a link -----------------------------------------------------

LINKED_TEXT = (
    '<div class="comment-content" data-id="7"><dl>'
    '<dt>Osservazioni</dt><dd>Vedi il <a href="https://bollettino.example/1">'
    'bollettino valanghe</a> di oggi</dd>'
    '<dt>Traccia GPX</dt>'
    '<dd><a href="https://www.gulliver.it/wp-content/uploads/a.gpx"></a></dd>'
    '<dt>Quota neve (m)</dt><dd>1800</dd></dl></div>'
)


def test_a_text_holding_a_link_is_no_track():
    found = extract_fragment(LINKED_TEXT, '7')
    assert found['texts'] == {'conditions': 'Vedi il bollettino valanghe di oggi'}
    assert found['gpx_url'] == f'{SITE}/wp-content/uploads/a.gpx'
    assert found['snow_alt'] == '1800'


def test_a_recording_redacts_a_text_holding_a_link():
    url = f'{SITE}/itinerari/x/2026/11/26/7/'
    body = contract.trim_body('gulliver', url, LINKED_TEXT.encode()).decode()
    assert 'bollettino valanghe' not in body and 'Vedi' not in body
    soup = htmlparse.parse(body)
    values = {
        htmlparse.text_of(dt): dt.find_next_sibling('dd') for dt in soup.select('dt')
    }
    text = htmlparse.text_of(values['Osservazioni'])
    assert re.fullmatch(r'\[text \d+ chars\]', text)
    assert values['Traccia GPX'].a['href'] == f'{SITE}/wp-content/uploads/a.gpx'
    assert htmlparse.text_of(values['Quota neve (m)']) == '1800'


def test_the_ski_routes_are_looked_up_before_the_re_readings(monkeypatch):
    looked_up = []
    reread = gulliver._Run._reread

    def spy(self):
        looked_up.append(self.route_fetches)
        reread(self)

    monkeypatch.setattr(gulliver._Run, '_reread', spy)
    run()
    assert looked_up[0] > 0


def test_a_redacted_text_keeps_no_link_below_it():
    page = '<p class="t">by <a href="/guser/jane/" title="jane">jane</a></p>'
    trimmed = htmlparse.trim(page, ['p.t'], redact=['p.t'])
    assert 'jane' not in trimmed
