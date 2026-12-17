import json
import os
from datetime import UTC, date, datetime
from unittest.mock import Mock, patch

import pytest
import requests
from sqlalchemy import select

from c2corg_api.avalanche_bulletins import pyavacore, region_registry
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
    return Mock(
        status_code=status, ok=200 <= status < 300, content=content, headers=headers
    )


def test_sources_and_urls():
    harvester = PyAvaCoreHarvester()
    sources = harvester.sources()
    assert len(sources) == 24
    assert 'NO:NO-3011' in sources
    assert harvester.url('NO:NO-3011') == NO_URL.format('3011')
    assert harvester.host('NO:NO-3011') == 'api01.nve.no'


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


def test_answer_without_bulletin():
    assert pyavacore.bulletins(FEEDS['NO'], 'NO-3011', b'[]') == []


def test_norway_single_day_without_tendency():
    day, *_ = json.loads(fixture('NO-3011.json'))
    day['PublishTime'] = '2026-12-16T14:33:21.307Z'
    [bulletin] = pyavacore.bulletins(FEEDS['NO'], 'NO-3011', json.dumps([day]).encode())
    assert bulletin['publicationTime'] == '2026-12-16T14:33:21.307000+00:00'
    assert bulletin['validTime']['startTime'] == '2026-12-17T00:00:00+01:00'
    assert 'tendency' not in bulletin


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


def test_harvest(harvest_session, clock):  # noqa: F811
    clock.now = datetime(2026, 12, 17, 16, 30, tzinfo=UTC)
    harvester = PyAvaCoreHarvester()
    harvester.sources = lambda: ['NO:NO-3011', 'NO:NO-3003']

    def fake_get(url, **kwargs):
        if url == NO_URL.format('3011'):
            days = json.loads(fixture('NO-3011.json'))
            days[1]['PublishTime'] = days[0]['PublishTime']
            return answer(200, json.dumps(days).encode())
        return answer(503)

    with patch(GET, side_effect=fake_get):
        runner.harvest_tick(all_harvesters=[harvester], workers=1)
    harvest_session.expire_all()
    rows = harvest_session.scalars(
        select(AvalancheBulletin).order_by(AvalancheBulletin.main_date)
    ).all()
    assert [(r.provider, r.lang, r.region_ids, r.main_date) for r in rows] == [
        ('NO', 'en', ['NO-3011'], date(2026, 12, 17)),
        ('NO', 'en', ['NO-3011'], date(2026, 12, 18)),
    ]
    assert {r.source_id for r in rows} == {'avalanche.pyavacore:NO:NO-3011'}
    ratings = harvest_session.execute(
        select(AvalancheBulletinRegion.region_id, AvalancheBulletinRegion.max_rating)
    ).all()
    assert sorted(ratings) == [('NO-3011', 1), ('NO-3011', 1)]
    sources = {s.id: s for s in harvest_session.scalars(select(HarvestSource))}
    assert sources['avalanche.pyavacore:NO:NO-3011'].last_publication == clock.now
    assert sources['avalanche.pyavacore:NO:NO-3003'].error_count == 1
