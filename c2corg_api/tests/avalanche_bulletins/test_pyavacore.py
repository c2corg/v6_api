import json
import os
import re
import threading
import time
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
import requests
from sqlalchemy import select

from c2corg_api.avalanche_bulletins import pyavacore, region_registry, store
from c2corg_api.avalanche_bulletins.cache import UpstreamError
from c2corg_api.avalanche_bulletins.pyavacore import FEEDS, PyAvaCoreHarvester
from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import NotModified, State
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
)
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.avalanche_bulletins.test_bra import FIXTURES
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401

GET = 'c2corg_api.avalanche_bulletins.pyavacore.requests.get'
NO_URL = (
    'https://api01.nve.no/hydrology/forecast/avalanche/v6.3.0/api/'
    'AvalancheWarningByRegion/Detail/{}/2/'
)


def fixture(name):
    with open(os.path.join(FIXTURES, name), 'rb') as f:
        return f.read()


def answer(status, content=b'', **headers):
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers)
    response._content = content
    response._content_consumed = True
    return response


def test_sources_and_urls():
    harvester = PyAvaCoreHarvester()
    sources = harvester.sources()
    # 24 regions of Norway, one source for each of the other services
    assert len(sources) == 24 + 6
    assert 'NO:NO-3011' in sources
    assert {'IS', 'CZ', 'PL', 'PL-12', 'AD', 'ES-CT'} <= set(sources)
    assert harvester.url('NO:NO-3011') == NO_URL.format('3011')
    assert harvester.host('NO:NO-3011') == 'api01.nve.no'
    assert harvester.url('CZ') == 'https://www.horskasluzba.cz/cz/avalanche-json'
    assert harvester.host('PL-12') == 'lawiny.topr.pl'
    assert harvester.host('AD') == 'www.meteo.ad'
    assert harvester.url('IS').startswith('https://xmlweather.vedur.is/avalanche?')
    # the day asked of ICGC is today's
    assert re.fullmatch(
        r'https://bpa\.icgc\.cat/api/apiext/butlletiglobal\?values=\d{4}-\d\d-\d\d;3',
        harvester.url('ES-CT'),
    )


# (service, recorded answer, regions kept, main date, first rating)
SERVICES = [
    ('IS', 'IS_forecast.xml', ['IS-SV'], '2026-12-18', 'moderate'),
    ('CZ', 'CZ.json', ['CZ-04', 'CZ-06'], '2026-12-17', 'low'),
    ('PL', 'PL.json', ['PL-01', 'PL-02', 'PL-03'], '2026-12-18', 'low'),
    ('PL-12', 'PL-12.html', ['PL-12-01', 'PL-12-02'], '2026-12-18', 'moderate'),
    ('AD', 'AD.xml', ['AD-01', 'AD-02', 'AD-03'], '2026-12-18', 'no_snow'),
    (
        'ES-CT',
        'ES-CT.json',
        sorted(region_registry.regions_of('ES-CT')),
        '2026-12-18',
        'moderate',
    ),
]


@pytest.mark.parametrize(
    ('service', 'name', 'regions', 'day', 'rating'),
    SERVICES,
    ids=[s[0] for s in SERVICES],
)
def test_services_as_caaml(service, name, regions, day, rating):
    found = pyavacore.bulletins(FEEDS[service], None, fixture(name))
    assert sorted(r['regionID'] for b in found for r in b['regions']) == regions
    assert {b['customData']['ALBINA']['mainDate'] for b in found} == {day}
    assert found[0]['dangerRatings'][0]['mainValue'] == rating
    # the provider of the bulletin if it gives one (GOPR), else the EAWS one
    assert found[0]['source']['provider']['name']
    # what `store.save` reads
    assert all(
        'startTime' in b['validTime'] and 'endTime' in b['validTime'] for b in found
    )


def test_no_forecast_out_of_season():
    # Iceland publishes its areas empty
    assert pyavacore.bulletins(FEEDS['IS'], None, fixture('IS.xml')) == []


def test_norway_sources_are_the_eaws_regions():
    # the 24 regions of NVE's type A are exactly the current EAWS NO ones
    assert set(FEEDS['NO'].keys) == set(region_registry.regions_of('NO'))


def test_norwegian_bulletins_as_caaml():
    found = pyavacore.bulletins(FEEDS['NO'], 'NO-3011', fixture('NO-3011.json'))
    # today and tomorrow: the last day of the answer is only a tendency
    assert [b['validTime']['startTime'][:10] for b in found] == [
        '2026-12-17',
        '2026-12-18',
    ]
    today, tomorrow = found
    assert today['regions'] == [{'regionID': 'NO-3011'}]
    assert today['dangerRatings'] == [
        {'mainValue': 'low', 'validTimePeriod': 'all_day'}
    ]
    assert today['avalancheProblems'][0]['problemType'] == 'wind_slab'
    assert today['source']['provider']['name'] == 'NVE'
    assert today['customData']['ALBINA']['mainDate'] == '2026-12-17'
    assert tomorrow['customData']['ALBINA']['mainDate'] == '2026-12-18'
    assert today['publicationTime'] != tomorrow['publicationTime']
    # NVE's detailed comments are Norwegian only: kept, as a fallback
    assert today['avalancheActivity']['comment']
    assert today['avalancheActivity']['highlights']


@pytest.mark.parametrize('content', [b'not json', b'{}', b'[{"a": 1}, {"a": 2}]'])
def test_invalid_answer(content):
    with pytest.raises(UpstreamError):
        pyavacore.bulletins(FEEDS['NO'], 'NO-3011', content)


@pytest.mark.parametrize(
    ('service', 'content'),
    [
        ('IS', b'<avalanche>'),
        ('CZ', b'{"a": 1}'),
        ('PL-12', b'<html></html>'),
        ('AD', b''),
    ],
)
def test_invalid_answer_of_other_services(service, content):
    with pytest.raises(UpstreamError):
        pyavacore.bulletins(FEEDS[service], None, content)


def test_xml_with_a_doctype_is_rejected():
    content = b'<!DOCTYPE t [<!ENTITY x "x">]>' + fixture('IS.xml').split(b'?>', 1)[1]
    with pytest.raises(UpstreamError, match='DTDForbidden'):
        pyavacore.bulletins(FEEDS['IS'], None, content)


def test_topr_changed_format_with_no_rating_is_an_error():
    html = fixture('PL-12.html').replace(b'-problems', b'-forecasts')
    with pytest.raises(UpstreamError, match='no usable danger rating'):
        pyavacore.bulletins(FEEDS['PL-12'], None, html)


def test_icgc_indexes_every_valid_day(harvest_session):  # noqa: F811
    bulletin = json.loads(fixture('ES-CT.json'))[0]
    bulletin['datavalidesabutlleti'] = '2026-12-20'
    parsed = pyavacore.bulletins(FEEDS['ES-CT'], None, json.dumps([bulletin]).encode())
    store.save(harvest_session, 'ES-CT', 'en', parsed)
    days = harvest_session.scalars(
        select(AvalancheBulletinRegion.main_date).order_by(
            AvalancheBulletinRegion.main_date
        )
    ).all()
    assert days == [date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 20)]


def test_answer_without_bulletin():
    assert pyavacore.bulletins(FEEDS['NO'], 'NO-3011', b'[]') == []


def test_norway_single_day_without_tendency():
    day, *_ = json.loads(fixture('NO-3011.json'))
    day['PublishTime'] = '2026-12-16T14:33:21.307Z'
    [bulletin] = pyavacore.bulletins(FEEDS['NO'], 'NO-3011', json.dumps([day]).encode())
    assert bulletin['publicationTime'] == '2026-12-16T14:33:21.307000+00:00'
    assert bulletin['validTime']['startTime'] == '2026-12-17T00:00:00+01:00'
    assert 'tendency' not in bulletin


def unrated(day):
    """NVE's placeholder of a day not forecast yet, at the dates of `day`."""
    return {
        **day,
        'DangerLevel': '0',
        'IsTendency': False,
        'RegId': 0,
        'PublishTime': day['ValidFrom'],
        'MainText': 'No Rating',
        'AvalancheProblems': None,
        'AvalancheDanger': None,
        'SnowSurface': None,
        'CurrentWeaklayers': None,
    }


def norway_days():
    """The days of the fixture, their texts (identical in it) told apart."""
    return [
        {**day, 'MainText': f'Text of the {day["ValidFrom"][8:10]}th'}
        for day in json.loads(fixture('NO-3011.json'))
    ]


def norway(days):
    return pyavacore.bulletins(FEEDS['NO'], 'NO-3011', json.dumps(days).encode())


def test_norway_leaves_out_the_days_not_forecast():
    d17, d18, d19 = norway_days()
    today, tomorrow = norway([d17, d18, unrated(d19)])
    assert today['tendency'][0]['comment'] == 'Text of the 18th'
    # "No Rating" is no tendency
    assert 'tendency' not in tomorrow


def test_norway_days_not_forecast_only():
    d17, d18, _ = norway_days()
    assert norway([unrated(d17), unrated(d18)]) == []


def test_norway_forecast_not_hidden_by_a_placeholder(session):
    d17, d18, _ = norway_days()
    store.save(session, 'NO', 'en', norway([d17, unrated(d18)]))
    noon = datetime(2026, 12, 17, 12, tzinfo=UTC)
    [latest] = store.latest_for_region(session, 'NO-3011', 'en', now=noon)
    assert latest['customData']['ALBINA']['mainDate'] == '2026-12-17'
    # published since, before 00:00 of its day
    store.save(session, 'NO', 'en', norway([d17, d18]))
    day = date(2026, 12, 18)
    [bulletin] = store.for_region_and_date(session, 'NO-3011', day, 'en')
    assert bulletin['dangerRatings'][0]['mainValue'] == 'low'
    row = session.get(AvalancheBulletinRegion, ('NO-3011', day))
    assert row.max_rating == 1
    assert row.publication_time == datetime.fromisoformat(d18['PublishTime'] + '+01:00')


def test_norway_harvest_without_any_forecast(harvest_session, clock):  # noqa: F811
    clock.now = datetime(2026, 12, 17, 16, 30, tzinfo=UTC)
    harvester = PyAvaCoreHarvester()
    harvester.sources = lambda: ['NO:NO-3011']
    days = [unrated(day) for day in norway_days()]
    with patch(GET, return_value=answer(200, json.dumps(days).encode())):
        runner.harvest_tick(all_harvesters=[harvester], workers=1)
    harvest_session.expire_all()
    assert harvest_session.scalars(select(AvalancheBulletin)).all() == []
    assert harvest_session.scalars(select(AvalancheBulletinRegion)).all() == []
    source = harvest_session.get(HarvestSource, 'avalanche.pyavacore:NO:NO-3011')
    assert source.error_count == 0
    assert source.last_success == clock.now


def test_conditional_get_and_errors():
    state = State('"abc"', 'Sun, 22 Nov 2026 16:00:00 GMT')
    with patch(GET, return_value=answer(200, b'[]', ETag='"d"')) as get:
        payload = PyAvaCoreHarvester().fetch('NO:NO-3011', state)
    headers = get.call_args.kwargs['headers']
    assert headers['If-None-Match'] == '"abc"'
    assert 'User-Agent' in headers
    assert get.call_args.args == (NO_URL.format('3011'),)
    assert (payload.content, payload.etag) == (b'[]', '"d"')
    with patch(GET, return_value=answer(304)), pytest.raises(NotModified):
        PyAvaCoreHarvester().fetch('NO:NO-3011', state)
    with patch(GET, return_value=answer(404)):
        assert PyAvaCoreHarvester().fetch('NO:NO-3011', State()).content == b''
    for failure in (answer(500), requests.exceptions.ConnectionError('down')):
        kwargs = {'side_effect': failure} if isinstance(failure, Exception) else {}
        with patch(GET, return_value=failure, **kwargs):
            with pytest.raises(UpstreamError):
                PyAvaCoreHarvester().fetch('NO:NO-3011', State())


def test_no_conditional_headers_for_a_new_dated_url():
    state = State('"old"', 'Wed, 16 Dec 2026 16:00:00 GMT')
    with patch(GET, return_value=answer(200, b'[]')) as get:
        PyAvaCoreHarvester().fetch('ES-CT', state)
    assert (
        not {'If-None-Match', 'If-Modified-Since'}
        & get.call_args.kwargs['headers'].keys()
    )


def test_oversized_download_is_not_stored(monkeypatch):
    monkeypatch.setattr(pyavacore, 'MAX_RESPONSE_BYTES', 8)
    with patch(GET, return_value=answer(200, b'0123456789')):
        with pytest.raises(UpstreamError, match='oversized payload'):
            PyAvaCoreHarvester().fetch('PL-12', State())


def test_slow_download_is_cut_while_a_read_is_pending(monkeypatch):
    monkeypatch.setattr(pyavacore, 'MAX_DOWNLOAD_SECONDS', 0.2)
    release = threading.Event()
    response = answer(200)
    response._content = False
    response._content_consumed = False

    def trickle(chunk_size=1, decode_unicode=False):
        # a server whose every read is within the timeout, but never ends
        while not release.wait(0.05):
            yield b'x'

    response.iter_content = trickle
    closed = []
    response.close = lambda: (closed.append(True), release.set())
    started = time.monotonic()
    try:
        with patch(GET, return_value=response):
            with pytest.raises(UpstreamError, match='too long'):
                PyAvaCoreHarvester().fetch('PL-12', State())
    finally:
        release.set()
    assert time.monotonic() - started < 2
    assert closed


def test_harvest(harvest_session, clock):  # noqa: F811
    clock.now = datetime(2026, 12, 17, 16, 30, tzinfo=UTC)
    harvester = PyAvaCoreHarvester()
    harvester.sources = lambda: ['NO:NO-3011', 'NO:NO-3003', 'CZ']

    def fake_get(url, **kwargs):
        if url == NO_URL.format('3011'):
            days = json.loads(fixture('NO-3011.json'))
            days[1]['PublishTime'] = days[0]['PublishTime']
            return answer(200, json.dumps(days).encode())
        if 'horskasluzba' in url:
            return answer(200, fixture('CZ.json'))
        return answer(503)

    with patch(GET, side_effect=fake_get):
        runner.harvest_tick(all_harvesters=[harvester], workers=1)
    harvest_session.expire_all()
    rows = harvest_session.scalars(
        select(AvalancheBulletin).order_by(
            AvalancheBulletin.main_date, AvalancheBulletin.region_ids
        )
    ).all()
    assert [(r.provider, r.lang, r.region_ids, r.main_date) for r in rows] == [
        ('CZ', 'cs', ['CZ-04'], date(2026, 12, 17)),
        ('CZ', 'cs', ['CZ-06'], date(2026, 12, 17)),
        ('NO', 'en', ['NO-3011'], date(2026, 12, 17)),
        ('NO', 'en', ['NO-3011'], date(2026, 12, 18)),
    ]
    assert {r.source_id for r in rows} == {
        'avalanche.pyavacore:NO:NO-3011',
        'avalanche.pyavacore:CZ',
    }
    ratings = harvest_session.execute(
        select(AvalancheBulletinRegion.region_id, AvalancheBulletinRegion.max_rating)
    ).all()
    assert sorted(ratings) == [
        ('CZ-04', 1),
        ('CZ-06', 1),
        ('NO-3011', 1),
        ('NO-3011', 1),
    ]
    sources = {s.id: s for s in harvest_session.scalars(select(HarvestSource))}
    assert sources['avalanche.pyavacore:NO:NO-3011'].last_publication == clock.now
    assert sources['avalanche.pyavacore:NO:NO-3003'].error_count == 1
