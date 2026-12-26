"""TEMPORARY: the backfillers of the partner sources, on fixtures (no network).

Delete with the other `backfill_*` files (c2corg/v6_api#2763).
"""

import dataclasses
import datetime
from pathlib import Path

import pytest

from c2corg_api.partners import backfill_sources as bf
from c2corg_api.partners.adapter import ParseError, SourceDisabled, SourceDown
from c2corg_api.partners.backfill_transport import (
    BackfillFixtureTransport,
    BackfillHttpTransport,
)
from c2corg_api.partners.lookups import MemoryLookupCache
from c2corg_api.partners.model import FetchContext, RateLimit
from c2corg_api.partners.sources import REGISTRY
from c2corg_api.partners.transport import HttpResponse

FIXTURES = Path(__file__).parent / 'backfill_fixtures'


def run(name, floor, pages=None, details=None, cursor=None, lookups=None, **ctx_kwargs):
    """Run a step on the fixtures, on the day of their recording."""
    backfiller = bf.BACKFILLERS[name]()
    pages = pages or backfiller.pages_per_run
    details = backfiller.details_per_run if details is None else details
    transport = BackfillFixtureTransport(
        FIXTURES, name, rate=RateLimit(0, backfiller.requests(pages, details), 1)
    )
    recorded = datetime.date.fromisoformat(transport.recorded_at)
    ctx = FetchContext(
        since=floor,
        now=datetime.datetime.combine(recorded, datetime.time(12), datetime.UTC),
        cursor=cursor,
        transport=transport,
        lookups=lookups if lookups is not None else MemoryLookupCache(),
        secrets={name: 'fixture' for name in REGISTRY[name].required_secrets},
        **ctx_kwargs,
    )
    return backfiller.step(ctx, pages, details), transport


def test_one_backfiller_per_source():
    assert set(bf.BACKFILLERS) == set(REGISTRY)
    for name, cls in bf.BACKFILLERS.items():
        assert cls.name == name
        assert cls().requests(cls.pages_per_run, cls.details_per_run) > 0


@pytest.mark.parametrize(
    'day,season',
    [
        (datetime.date(2026, 8, 31), 2026),
        (datetime.date(2026, 9, 1), 2027),
        (datetime.date(2026, 11, 28), 2027),
    ],
)
def test_season_of(day, season):
    assert bf.season_of(day) == season


# -- skitour.fr --------------------------------------------------------------


def test_skitour_walks_the_seasons_down_to_the_floor():
    result, transport = run('skitour', datetime.date(2025, 1, 1))
    # seasons 2027 (the recording), 2026 (30 outings), 2025 (empty); 2024
    # ends before the floor; and a page of the topos (no fixture: not read)
    assert transport.request_count == 4
    assert result.cursor == {'season': 2024, 'page': 1, 'done': True}
    ids = {o.external_id for o in result.outings}
    assert '188918' in ids
    assert len(ids) == 60
    old = next(o for o in result.outings if o.external_id == '188918')
    assert old.date == datetime.date(2025, 12, 13)
    assert old.source == 'skitour' and old.author.startswith('user')
    assert old.url == 'https://skitour.fr/sorties/188918'


def test_skitour_resumes_and_keeps_to_its_pages():
    first, transport = run('skitour', datetime.date(2025, 1, 1), pages=1)
    assert transport.request_count == 2  # the page and one of the topos
    assert first.cursor == {'season': 2026, 'page': 1}
    second, _ = run('skitour', datetime.date(2025, 1, 1), pages=1, cursor=first.cursor)
    assert len(second.outings) == 30 and '188918' in {
        o.external_id for o in second.outings
    }
    assert second.cursor == {'season': 2025, 'page': 1}


def test_skitour_pages_a_full_season(monkeypatch):
    monkeypatch.setattr(bf.SkitourBackfill, 'PAGE_SIZE', 2)
    calls = []

    class Transport:
        request_count = 0

        def get(self, url, *, params=None, headers=None):
            if url.endswith('/api/topos'):  # the topos page of the step
                return HttpResponse(404, {}, b'', url)
            calls.append(dict(params))
            # a full page (2 outings), then the rest of the season (none)
            if params['p'] == 1:
                body = (
                    b'[{"id": "1", "titre": "a", "date": "1770000000"},'
                    b' {"id": "2", "titre": "b", "date": "1770000000"}]'
                )
            else:
                body = b'[]'
            return HttpResponse(200, {}, body, url)

    ctx = FetchContext(
        since=datetime.date(2026, 1, 1),
        now=datetime.datetime(2026, 3, 1, tzinfo=datetime.UTC),
        cursor=None,
        transport=Transport(),
        lookups=MemoryLookupCache(),
        secrets={'SKITOUR_API_KEY': 'k'},
    )
    result = bf.SkitourBackfill().step(ctx, 5, 0)
    assert [(c['a'], c['p']) for c in calls] == [(2026, 1), (2026, 2)]
    assert result.cursor == {'season': 2025, 'page': 1, 'done': True}
    assert all(c['l'] == 2 and c['c'] == 1 for c in calls)


def test_skitour_needs_its_key():
    ctx = FetchContext(
        since=datetime.date(2025, 1, 1),
        now=datetime.datetime(2026, 3, 1, tzinfo=datetime.UTC),
        cursor=None,
        transport=None,
        lookups=MemoryLookupCache(),
        secrets={},
    )
    with pytest.raises(SourceDisabled):
        bf.SkitourBackfill().step(ctx, 1, 0)


@pytest.mark.parametrize(
    ('cursor', 'floor', 'rewound'),
    [
        # done: the season of the floor was not read
        (
            {'season': 2022, 'page': 1, 'done': True},
            datetime.date(2022, 9, 1),
            {'season': 2022, 'page': 1},
        ),
        # part way, above the floor: nothing dropped, the walk goes on
        (
            {'season': 2025, 'page': 3},
            datetime.date(2022, 9, 1),
            {'season': 2025, 'page': 3},
        ),
        # a floor in a season: that one was read in part
        (
            {'season': 2022, 'page': 1, 'done': True},
            datetime.date(2023, 1, 1),
            {'season': 2023, 'page': 1},
        ),
        (
            {'season': 2023, 'page': 2},
            datetime.date(2023, 1, 1),
            {'season': 2023, 'page': 1},
        ),
    ],
)
def test_skitour_rewinds_to_the_newest_season_not_read_whole(cursor, floor, rewound):
    assert bf.SkitourBackfill().rewind(cursor, floor) == rewound


# -- gulliver.it -------------------------------------------------------------

FLOOR = datetime.date(2022, 9, 1)


class Gulliver:
    """The gulliver fixtures, with the answer of some addresses changed."""

    def __init__(self, change=None):
        self.inner = BackfillFixtureTransport(FIXTURES, 'gulliver')
        self.change = change or {}
        self.calls = []

    @property
    def request_count(self):
        return self.inner.request_count

    def get(self, url, *, params=None, headers=None):
        self.calls.append((url, dict(headers or {})))
        response = self.inner.get(url, params=params)
        for end, change in self.change.items():
            if url.endswith(end):
                return change(response)
        return response


def walk(transport=None, details=40, cursor=None, lookups=None, **kwargs):
    ctx = FetchContext(
        since=FLOOR,
        now=datetime.datetime(2026, 11, 27, tzinfo=datetime.UTC),
        cursor=cursor,
        transport=transport or Gulliver(),
        lookups=lookups if lookups is not None else MemoryLookupCache(),
        secrets={},
        **kwargs,
    )
    return bf.GulliverBackfill().step(ctx, 1, details)


def asked(transport):
    """The ids of the reports asked alone."""
    return [u.split('/')[-2] for u, headers in transport.calls if headers]


def test_gulliver_reads_every_report_of_the_routes_alone():
    lookups, transport = MemoryLookupCache(), Gulliver()
    result = walk(transport, lookups=lookups)
    assert result.cursor == {'after': 'vecchia-via', 'left': 0, 'done': True}
    assert result.item_errors == 0
    outings = {o.external_id: o for o in result.outings}
    # '10' and '1' are before the floor: not asked
    assert sorted(outings) == sorted(asked(transport)) == ['11', '12', '13', '20', '30']
    assert result.skipped['too_old'] == 2
    assert all(h == {'X-Request-Type': 'fetch'} for _, h in transport.calls if h)
    assert outings['11'].texts == {'narrative': '[text 11]'}
    assert outings['11'].snow == {'line_m': 1500}
    assert outings['13'].gpx_url.endswith('/a.gpx')
    assert outings['12'].gpx_url is None
    assert outings['13'].author == 'user2'
    assert all(o.geom_quality == 'start' for o in outings.values())
    assert lookups.get('route:200') is not None
    # only the routes of a kept outing are cached
    assert lookups.get('route:100') is None


def test_gulliver_shares_its_requests_between_routes_and_reports():
    lookups, first = MemoryLookupCache(), Gulliver()
    result = walk(first, details=4, lookups=lookups)
    # punta-nuova and its report, saurel-cima and one report of its three
    assert asked(first) == ['30', '13']
    assert result.cursor == {
        'after': 'punta-nuova',
        'left': 3,
        'route': 'saurel-cima',
        'below': 13,
    }

    second = Gulliver()
    result = walk(second, cursor=result.cursor, lookups=lookups)
    # the list of the routes is cached; the report already read is not asked
    assert asked(second) == ['12', '11', '20']
    assert second.request_count == 6
    assert result.cursor == {'after': 'vecchia-via', 'left': 0, 'done': True}


def test_gulliver_always_advances():
    lookups, cursor, read = MemoryLookupCache(), None, []
    for _ in range(20):
        transport = Gulliver()
        result = walk(transport, details=0, cursor=cursor, lookups=lookups)
        cursor = result.cursor
        read += asked(transport)
        if cursor.get('done'):
            break
    assert read == ['30', '13', '12', '11', '20']


def test_gulliver_asks_nothing_about_a_stored_report():
    transport = Gulliver()
    result = walk(transport, stored=lambda ids: {'30', '12'} & set(ids))
    assert asked(transport) == ['13', '11', '20']
    assert sorted(o.external_id for o in result.outings) == ['11', '13', '20']
    assert result.skipped['already_stored'] == 2


def test_gulliver_ignores_the_place_in_a_route_that_is_not_next():
    transport = Gulliver()
    cursor = {'after': 'punta-nuova', 'left': 3, 'route': 'gone', 'below': 12}
    walk(transport, cursor=cursor)
    assert asked(transport) == ['13', '12', '11', '20']


def test_gulliver_ignores_the_cursor_of_the_api_walk():
    result = walk(details=2, cursor={'page': 1321})
    assert result.cursor == {'after': 'punta-nuova', 'left': 3}


def test_gulliver_asks_no_report_of_an_activity_c2c_has_not():
    def cycling(response):
        body = response.body.replace(b'data-code="skimo"', b'data-code="cycle"')
        return dataclasses.replace(response, body=body)

    transport = Gulliver({'/itinerari/saurel-cima/': cycling})
    result = walk(transport)
    assert asked(transport) == ['30', '20']
    assert result.skipped['unmapped_activity:cycle'] == 4


@pytest.mark.parametrize(
    ('status', 'body', 'errors', 'skipped'),
    [(404, b'', 0, 'report_lookup_empty'), (200, b'<html></html>', 1, None)],
)
def test_gulliver_report_that_is_not_there(status, body, errors, skipped):
    def gone(response):
        return dataclasses.replace(response, status=status, body=body)

    result = walk(Gulliver({'/13/': gone}))
    assert '13' not in {o.external_id for o in result.outings}
    assert result.item_errors == errors
    assert skipped is None or result.skipped[skipped] == 1
    assert result.cursor['done'] is True


@pytest.mark.parametrize(
    ('down', 'counted'),
    [
        (['/itinerari/punta-nuova/'], 'route_unread'),
        (['/13/'], 'report_unread'),
        (['/13/', '/12/', '/11/'], None),
    ],
)
def test_gulliver_gives_up_on_failures_in_a_row_only(down, counted):
    def fail(response):
        raise SourceDown('HTTP 500')

    transport = Gulliver(dict.fromkeys(down, fail))
    if counted is None:
        with pytest.raises(SourceDown):
            walk(transport)
        return
    result = walk(transport)
    assert result.skipped[counted] == 1
    assert result.cursor['done'] is True


def test_gulliver_passes_over_failing_reports_when_the_site_answers():
    def fail(response):
        raise SourceDown('HTTP 500')

    class Answering(Gulliver):
        def get(self, url, *, params=None, headers=None):
            if url == bf.gulliver.FRONT_PAGE_URL:
                return HttpResponse(200, {}, b'{}', url)
            return super().get(url, params=params, headers=headers)

    result = walk(Answering(dict.fromkeys(['/13/', '/12/', '/11/'], fail)))
    # punta-nuova is kept; saurel-cima, with no other report to ask, is over
    assert [o.external_id for o in result.outings] == ['30']
    assert result.skipped['report_unread'] == 3
    assert result.cursor == {'after': 'saurel-cima', 'left': 2}


@pytest.mark.parametrize(
    'end', ['/sitemap_index.xml', '/itinerari/saurel-cima/'], ids=['sitemap', 'link']
)
def test_gulliver_asks_nothing_of_another_site(end):
    def elsewhere(response):
        # the addresses of one sitemap, or of the reports of one route
        old, new = (
            (b'www.gulliver.it/route-sitemap2', b'other.example/route-sitemap2')
            if end.endswith('.xml')
            else (b'www.gulliver.it/itinerari/', b'other.example/itinerari/')
        )
        assert old in response.body
        return dataclasses.replace(response, body=response.body.replace(old, new))

    transport = Gulliver({end: elsewhere})
    result = walk(transport)
    assert all(url.startswith(f'{bf.gulliver.SITE}/') for url, _ in transport.calls)
    assert result.cursor['done'] is True


# -- bivouak.net -------------------------------------------------------------


def test_bivouak_walks_each_sport():
    result, transport = run('bivouak', datetime.date(2026, 9, 1), pages=12, details=2)
    assert transport.request_count == 12  # 10 pages of lists, 2 detail pages
    assert result.cursor == {'sport': 5, 'start': 1, 'done': True}
    assert result.item_errors == 0
    assert all(o.date >= datetime.date(2026, 9, 1) for o in result.outings)
    assert result.skipped['too_old'] > 0
    assert result.skipped['location_deferred'] == len(result.outings) - 2
    sports = {o.source_activity for o in result.outings}
    assert {'ski', 'rando', 'parapente'} <= sports


def test_bivouak_resumes_from_its_cursor():
    first, _ = run('bivouak', datetime.date(2026, 9, 1), pages=2, details=0)
    assert first.cursor == {'sport': 1, 'start': 1}
    second, _ = run(
        'bivouak', datetime.date(2026, 9, 1), pages=2, details=0, cursor=first.cursor
    )
    assert {o.source_activity for o in second.outings} == {'rando'}
    assert second.cursor == {'sport': 2, 'start': 1}


def test_bivouak_page_past_the_end():
    class Transport:
        request_count = 0

        def get(self, url, *, params=None, headers=None):
            body = '<html><body><p>Aucune sortie ici pour le moment</p></body></html>'
            return HttpResponse(200, {}, body.encode(), url)

    ctx = FetchContext(
        since=datetime.date(2000, 1, 1),
        now=datetime.datetime(2026, 11, 28, tzinfo=datetime.UTC),
        cursor={'sport': 4, 'start': 300},
        transport=Transport(),
        lookups=MemoryLookupCache(),
        secrets={},
    )
    result = bf.BivouakBackfill().step(ctx, 3, 0)
    assert result.cursor == {'sport': 5, 'start': 1, 'done': True}


def test_bivouak_page_without_a_list_fails():
    class Transport:
        request_count = 0

        def get(self, url, *, params=None, headers=None):
            return HttpResponse(200, {}, b'<html><body>?</body></html>', url)

    ctx = FetchContext(
        since=datetime.date(2000, 1, 1),
        now=datetime.datetime(2026, 11, 28, tzinfo=datetime.UTC),
        cursor=None,
        transport=Transport(),
        lookups=MemoryLookupCache(),
        secrets={},
    )
    with pytest.raises(ParseError):
        bf.BivouakBackfill().step(ctx, 1, 0)


# -- gipfelbuch.ch -----------------------------------------------------------


def test_gipfelbuch_posts_the_form_down_to_the_floor():
    result, transport = run(
        'gipfelbuch', datetime.date(2026, 11, 22), pages=5, details=2
    )
    # the listing (token), offsets 0, 66, 132, two summit pages
    assert transport.request_count == 6
    assert result.cursor == {'offset': 198, 'done': True}
    assert result.item_errors == 0
    assert len(result.outings) == 6
    assert sum(o.geom_quality == 'summit' for o in result.outings) == 2
    first = result.outings[0]
    assert first.url == f'https://www.gipfelbuch.ch/verhaeltnisse/{first.external_id}'
    assert first.lang == 'de' and first.elevation_max and first.summit_name
    assert first.author.startswith('user')


def test_gipfelbuch_rows_read_as_the_listing():
    """A rendered row gives the outing the listing page would give."""
    template = (
        '<article class="item list-item{{#isinactive}} inactive{{/isinactive}}" '
        'id="conditions{{id}}"><span class="column main-icon"><i data-tooltip='
        '"{{type}}"></i></span><span class="main-title"><div class="main" '
        'data-tooltip="{{mainpoint}}">{{mainpoint}}</div></span><span class='
        '"regions"><div>{{region}}</div><div>{{region_group}}</div></span><span '
        'class="information"><span class="date" data-tooltip="{{#isnew}}Neuer '
        'Eintrag<br>{{/isnew}}Datum Tour: {{datum}}">{{datum}}</span>'
        '{{#hasautorinfos}}<div class="autor-infos"><span>{{autor}}</span></div>'
        '{{/hasautorinfos}}</span></article>'
    )
    markup = bf.render_template(
        template,
        {
            'id': 7,
            'type': 'Skitour',
            'mainpoint': 'Piz "Test" (3001m)',
            'region': 'CH - Graubünden',
            'region_group': 'Schweiz',
            'datum': '06.03.2026',
            'isnew': True,
            'isinactive': False,
            'hasautorinfos': True,
            'autor': 'a &amp; b',
        },
    )
    assert 'inactive' not in markup
    assert 'Neuer Eintrag' in markup
    assert 'data-tooltip="Piz &quot;Test&quot; (3001m)"' in markup
    assert '{{' not in markup


def test_gipfelbuch_end_of_the_list():
    class Transport:
        request_count = 0

        def get(self, url, *, params=None, headers=None):
            body = b'<input id="dvf_csrf_token" name="dvf_csrf_token" value="t">'
            return HttpResponse(200, {}, body, url)

        def post(self, url, *, data, headers=None):
            assert data['dvf_csrf_token'] == 't'
            assert data['filter_conditions_offset'] == '990'
            body = (
                b'{"items": [{"message": "Es wurden keine Eintr\\u00e4ge gefunden"}],'
                b' "meta": {"total": 3}, "template": "<div>{{message}}</div>"}'
            )
            return HttpResponse(200, {}, body, url)

    ctx = FetchContext(
        since=datetime.date(2000, 1, 1),
        now=datetime.datetime(2026, 11, 28, tzinfo=datetime.UTC),
        cursor={'offset': 990},
        transport=Transport(),
        lookups=MemoryLookupCache(),
        secrets={},
    )
    result = bf.GipfelbuchBackfill().step(ctx, 3, 0)
    assert result.cursor == {'offset': 990, 'done': True}
    assert result.outings == []


def test_gipfelbuch_without_token_fails():
    class Transport:
        request_count = 0

        def get(self, url, *, params=None, headers=None):
            return HttpResponse(200, {}, b'<html></html>', url)

    ctx = FetchContext(
        since=datetime.date(2000, 1, 1),
        now=datetime.datetime(2026, 11, 28, tzinfo=datetime.UTC),
        cursor=None,
        transport=Transport(),
        lookups=MemoryLookupCache(),
        secrets={},
    )
    with pytest.raises(ParseError, match='token'):
        bf.GipfelbuchBackfill().step(ctx, 1, 0)


# -- skitourenportal.eu ------------------------------------------------------


def test_skitourenportal_walks_each_state():
    result, transport = run('skitourenportal', datetime.date(2026, 10, 1), pages=12)
    assert transport.request_count == 8
    assert result.cursor == {'state': 5, 'page': 1, 'done': True}
    assert result.item_errors == 0
    assert result.outings and all(
        o.activities == ('skitouring',) and o.country == 'AT' for o in result.outings
    )
    assert {o.region for o in result.outings} >= {'Salzburg'}
    assert any(o.geom_quality == 'route' for o in result.outings)


def test_skitourenportal_resumes_within_a_state():
    first, transport = run('skitourenportal', datetime.date(2026, 10, 1), pages=1)
    assert transport.request_count == 1
    assert first.cursor == {'state': 0, 'page': 2}
    second, _ = run(
        'skitourenportal', datetime.date(2026, 10, 1), pages=1, cursor=first.cursor
    )
    assert second.cursor == {'state': 1, 'page': 1}


# -- on-ice.it ---------------------------------------------------------------


def test_onice_walks_the_list_of_each_type():
    result, transport = run('onice', datetime.date(2026, 10, 1), pages=5, details=2)
    # the first page of the 5 types (3 rows each: each list ends), 2 details
    assert transport.request_count == 7
    assert result.cursor == {'type': 5, 'start': 0, 'done': True}
    assert result.item_errors == 0
    detailed = [o for o in result.outings if o.rating_raw]
    assert len(detailed) == 2
    assert {o.external_id for o in detailed} == {'1-26073', '1-26072'}
    assert {o.source_activity for o in result.outings} >= {'scialpinismo', 'mtb'}


# -- transports --------------------------------------------------------------


def test_fixture_post_matches_the_form_fields():
    transport = BackfillFixtureTransport(FIXTURES, 'gipfelbuch')
    response = transport.post(
        bf.GIPFELBUCH_LIST_URL,
        data={'dvf_csrf_token': 'anything', 'filter_conditions_offset': '66'},
    )
    assert response.status == 200
    assert response.json()['items']


def test_http_post_is_polite_and_budgeted():
    sent = []

    class Session:
        def post(self, url, data=None, headers=None, timeout=None):
            sent.append((url, data, headers))

            class Raw:
                status_code = 200
                headers = {}
                content = b'{}'

            Raw.url = url
            return Raw()

    sleeps = []
    clock = iter([0.0, 0.0, 0.5, 0.5, 0.5, 0.5]).__next__
    transport = BackfillHttpTransport(
        RateLimit(2.0, 2, 5), session=Session(), sleep=sleeps.append, clock=clock
    )
    transport.post('https://a.example/x', data={'k': 'v'})
    transport.post('https://a.example/x', data={'k': 'w'})
    assert sleeps == [1.5]
    assert sent[0][2]['User-Agent'] == BackfillHttpTransport.USER_AGENT
    assert 'backfill' in BackfillHttpTransport.USER_AGENT
    with pytest.raises(SourceDown, match='budget'):
        transport.post('https://a.example/x', data={})


# -- the fixtures -------------------------------------------------------------


def test_backfill_fixtures_hold_no_partner_text_nor_identity():
    """As `test_fixtures_licence` for the harvest fixtures: placeholders only."""
    import json
    import re

    from c2corg_api.partners import contract
    from c2corg_api.tests.partners.test_fixtures_licence import _free_text

    for directory in sorted(p for p in FIXTURES.iterdir() if p.is_dir()):
        manifest = json.loads((directory / 'manifest.json').read_text('utf-8'))
        for entry in manifest['entries']:
            path = directory / entry['file']
            text = path.read_text(encoding='utf-8')
            assert not re.search(r'[\w.+-]+@[\w-]+\.\w', text), path
            if path.suffix != '.json':
                continue
            data = json.loads(text)
            endpoint = contract.endpoint_of(entry['url'], manifest['source'])
            assert list(_free_text(data, manifest['source'], endpoint)) == [], path
            for item in data.get('items', []) if isinstance(data, dict) else []:
                assert 'contentpreview' not in item and 'routename' not in item
                assert re.fullmatch(r'user\d+', item.get('autor', 'user0')), path
