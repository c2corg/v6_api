import json
import os
from datetime import datetime
from unittest.mock import Mock, patch

import pytest
import requests

from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.tests.avalanche_bulletins.test_bra import FIXTURES
from c2corg_api.tests.contract import check_snapshot, contract

BULLETIN = ('GET', '/avalanche/bulletins')
PDF = ('GET', '/avalanche/bulletins/{region_id}/pdf')

GET = 'c2corg_api.avalanche_bulletins.meteofrance.requests.get'
CAAML_GET = 'c2corg_api.avalanche_bulletins.caaml.requests.get'
REDIS_DOWN = 'c2corg_api.caching.cache_status.is_down'


def answer(status, content=b''):
    """Return a fake answer of the Météo-France API."""
    return Mock(status_code=status, ok=200 <= status < 300, content=content)


def bra(massif):
    with open(os.path.join(FIXTURES, f'BRA_{massif}.xml'), 'rb') as f:
        return f.read()


@pytest.fixture(autouse=True)
def meteofrance_key(monkeypatch):
    """Set the key of the Météo-France API, whose answers the tests fake."""
    monkeypatch.setenv('METEOFRANCE_API_KEY', 'contract-test-key')


@pytest.fixture(autouse=True)
def recorded_day(monkeypatch):
    """Answer as on the day the fixtures were recorded (they get stale after)."""
    monkeypatch.setattr(
        'c2corg_api.avalanche_bulletins.regions._now',
        lambda: datetime(2026, 11, 22, 12, tzinfo=CET),
    )


def caaml(name):
    with open(os.path.join(FIXTURES, name), 'rb') as f:
        return f.read()


def json_answer(status, content=b''):
    """Return a fake answer of a CAAML service."""
    response = answer(status, content)
    response.json.side_effect = lambda: json.loads(content)
    return response


def slf(**fields):
    """Return a CAAML file of one bulletin, its times without offset."""
    bulletin = {
        'regions': [{'regionID': 'CH-1112'}],
        'validTime': {
            'startTime': '2026-11-22T08:00:00',
            'endTime': '2026-11-22T17:00:00',
        },
        **fields,
    }
    return json.dumps({'bulletins': [bulletin]}).encode()


@pytest.mark.usefixtures('client')
class TestAvalancheBulletin:
    @contract(BULLETIN)
    def test_bulletin(self, browser):
        with patch(GET, return_value=answer(200, bra(3))) as get:
            response = browser.get('/avalanche/bulletins?region=FR-03')
            # the second answer comes from the cache
            browser.get('/avalanche/bulletins?region=FR-03')
        check_snapshot('avalanche_bulletin', response)
        assert get.call_count == 1
        assert get.call_args.kwargs['params'] == {'id-massif': 3, 'format': 'xml'}
        assert get.call_args.kwargs['headers']['apikey'] == 'contract-test-key'
        [bulletin] = response.json['bulletins']
        assert bulletin['regions'][0]['regionID'] == 'FR-03'

    @contract(BULLETIN)
    def test_no_bulletin_out_of_season(self, browser):
        with patch(GET, return_value=answer(404, b'{"detail":"no matching blob"}')):
            response = browser.get('/avalanche/bulletins?region=FR-41')
        assert response.json == {'bulletins': []}

    @contract(BULLETIN)
    def test_unknown_region(self, browser):
        with patch(GET) as get:
            response = browser.get('/avalanche/bulletins?region=FR-71', status=404)
            browser.get('/avalanche/bulletins?region=XX-12', status=404)
            # massif_of takes it, but it is no region
            browser.get('/avalanche/bulletins?region=FR-3', status=404)
            browser.get('/avalanche/bulletins?region=XX&date=2026-11-22', status=404)
        check_snapshot('avalanche_bulletin_unknown_region', response)
        get.assert_not_called()

    @contract(BULLETIN)
    @pytest.mark.parametrize(
        ('params', 'name'),
        [
            ({}, 'region'),
            ({'region': ''}, 'region'),
            ({'region': 'fr-03'}, 'region'),
            ({'region': 'FR-03,FR-06'}, 'region'),
            ({'region': 'FR-03', 'date': '2026-02-30'}, 'date'),
            ({'region': 'FR-03', 'date': '20261122'}, 'date'),
            ({'region': 'FR-03', 'date': 'today'}, 'date'),
        ],
    )
    def test_invalid_parameters(self, browser, params, name):
        response = browser.get('/avalanche/bulletins', params=params, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('querystring', name)

    @contract(BULLETIN)
    def test_invalid_language(self, browser):
        browser.get('/avalanche/bulletins?region=FR-03&lang=xx', status=422)

    @contract(BULLETIN)
    @pytest.mark.parametrize(
        'region_id',
        # without an on-demand fetch (pyAvaCore), retired, or holding others
        # whose services differ
        ['NO-3011', 'PL-12', 'AT', 'ES-CT-L-04'],
    )
    def test_known_without_fetch(self, browser, region_id):
        with patch(GET) as get, patch(CAAML_GET) as fetch:
            response = browser.get(f'/avalanche/bulletins?region={region_id}')
        get.assert_not_called()
        fetch.assert_not_called()
        assert response.json == {'bulletins': []}
        assert response.headers['Cache-Control'] == 'public, max-age=300'

    @contract(BULLETIN)
    def test_meteofrance_down(self, browser):
        with patch(GET, side_effect=requests.exceptions.ConnectionError('down')):
            response = browser.get('/avalanche/bulletins?region=FR-03', status=503)
        check_snapshot('avalanche_bulletin_unavailable', response)

    @contract(BULLETIN)
    def test_last_bulletin_while_meteofrance_is_down(self, browser):
        with patch(GET, return_value=answer(200, bra(3))):
            browser.get('/avalanche/bulletins?region=FR-03')
        expired = patch(
            'c2corg_api.avalanche_bulletins.cache.expiration', return_value=0
        )
        with expired, patch(GET, return_value=answer(502)) as get:
            response = browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_called_once()
        assert response.json['bulletins'][0]['regions'][0]['regionID'] == 'FR-03'

    @contract(BULLETIN)
    def test_invalid_bulletin(self, browser):
        with patch(GET, return_value=answer(200, b'<BULLETINS_NEIGE_AVALANCHE')):
            browser.get('/avalanche/bulletins?region=FR-03', status=503)
        # well-formed, but without the massif nor the dates
        with patch(GET, return_value=answer(200, b'<BULLETINS_NEIGE_AVALANCHE/>')):
            browser.get('/avalanche/bulletins?region=FR-03', status=503)

    @contract(BULLETIN)
    def test_no_key(self, browser, monkeypatch):
        monkeypatch.delenv('METEOFRANCE_API_KEY')
        with patch(GET) as get:
            browser.get('/avalanche/bulletins?region=FR-03', status=503)
        get.assert_not_called()

    @contract(BULLETIN)
    def test_cache_down(self, browser, monkeypatch):
        # without the cache, the bulletin is fetched each time, and no last copy
        with patch(REDIS_DOWN, return_value=True):
            with patch(GET, return_value=answer(200, bra(3))) as get:
                browser.get('/avalanche/bulletins?region=FR-03')
                browser.get('/avalanche/bulletins?region=FR-03')
            assert get.call_count == 2
            monkeypatch.delenv('METEOFRANCE_API_KEY')
            browser.get('/avalanche/bulletins?region=FR-03', status=503)
            browser.get('/avalanche/bulletins/FR-03/pdf', status=503)


@pytest.mark.usefixtures('client')
class TestAvalancheBulletinPdf:
    @contract(PDF)
    def test_pdf(self, browser):
        with patch(GET, return_value=answer(200, b'%PDF-1.7')) as get:
            response = browser.get('/avalanche/bulletins/FR-03/pdf')
        check_snapshot('avalanche_bulletin_pdf', response, ['Content-Disposition'])
        assert response.body == b'%PDF-1.7'
        assert get.call_args.kwargs['params'] == {'id-massif': 3, 'format': 'pdf'}

    @contract(PDF)
    def test_no_pdf_out_of_season(self, browser):
        with patch(GET, return_value=answer(404)):
            browser.get('/avalanche/bulletins/FR-03/pdf', status=404)

    @contract(PDF)
    def test_unknown_region(self, browser):
        browser.get('/avalanche/bulletins/FR-99/pdf', status=404)

    @contract(PDF)
    def test_invalid_region(self, browser):
        response = browser.get('/avalanche/bulletins/fr-03/pdf', status=400)
        [error] = response.json['errors']
        assert error['name'] == 'region_id'

    @contract(PDF)
    def test_meteofrance_down(self, browser):
        with patch(GET, return_value=answer(500)):
            browser.get('/avalanche/bulletins/FR-03/pdf', status=503)


@pytest.mark.usefixtures('client')
class TestCaamlBulletin:
    @contract(BULLETIN)
    def test_bulletin_of_a_region(self, browser):
        with patch(
            CAAML_GET, return_value=json_answer(200, caaml('CH_fr.json'))
        ) as get:
            response = browser.get(
                '/avalanche/bulletins', params={'region': 'CH-1112', 'lang': 'fr'}
            )
            # the other region of the same file: from the cache
            other = browser.get(
                '/avalanche/bulletins', params={'region': 'CH-1113', 'lang': 'fr'}
            )
        check_snapshot('avalanche_bulletin_caaml', response)
        get.assert_called_once()
        assert get.call_args.args[0] == 'https://aws.slf.ch/api/bulletin/caaml/fr/json'
        [bulletin] = response.json['bulletins']
        assert [r['regionID'] for r in bulletin['regions']] == ['CH-1112']
        assert bulletin['source']['provider']['name'] == 'SLF'
        assert bulletin['customData']['ALBINA'] == {'mainDate': '2026-11-22'}
        assert [r['regionID'] for r in other.json['bulletins'][0]['regions']] == [
            'CH-1113'
        ]

    @contract(BULLETIN)
    def test_region_holding_others(self, browser):
        # as the stored ones: CH-11 holds CH-1112 and CH-1113
        with patch(CAAML_GET, return_value=json_answer(200, caaml('CH_fr.json'))):
            response = browser.get('/avalanche/bulletins?region=CH-11')
        assert len(response.json['bulletins']) == 2

    @contract(BULLETIN)
    def test_all_the_bulletins_of_a_service(self, browser):
        with patch(CAAML_GET, return_value=json_answer(200, caaml('IT-23_fr.json'))):
            response = browser.get(
                '/avalanche/bulletins', params={'region': 'IT-23', 'lang': 'fr'}
            )
        assert len(response.json['bulletins']) == 3

    @contract(BULLETIN)
    def test_english_when_the_language_is_not_published(self, browser):
        with patch(CAAML_GET, return_value=json_answer(404)) as get:
            response = browser.get(
                '/avalanche/bulletins', params={'region': 'SI-1', 'lang': 'fr'}
            )
        assert get.call_args.args[0].endswith('/SI_en_CAAMLv6.json')
        # no file out of season
        assert response.json == {'bulletins': []}

    @contract(BULLETIN)
    def test_last_season_is_not_shown(self, browser):
        with patch(CAAML_GET, return_value=json_answer(200, caaml('AT-07_en.json'))):
            response = browser.get('/avalanche/bulletins?region=AT-07-05')
        assert response.json == {'bulletins': []}

    @contract(BULLETIN)
    def test_not_caaml(self, browser):
        with patch(CAAML_GET, return_value=json_answer(200, b'{"bulletins": 3}')):
            browser.get('/avalanche/bulletins?region=CH-1112', status=503)
        with patch(CAAML_GET, return_value=json_answer(200, b'<html>')):
            browser.get('/avalanche/bulletins?region=CH-1113', status=503)
        with patch(CAAML_GET, return_value=json_answer(200, slf(source='SLF'))):
            browser.get('/avalanche/bulletins?region=CH-1112', status=503)

    @contract(BULLETIN)
    def test_times_without_offset(self, browser):
        with patch(CAAML_GET, return_value=json_answer(200, slf())):
            response = browser.get('/avalanche/bulletins?region=CH-1112')
        [bulletin] = response.json['bulletins']
        assert bulletin['customData']['ALBINA'] == {'mainDate': '2026-11-22'}

    @contract(PDF)
    def test_no_pdf(self, browser):
        with patch(CAAML_GET) as get:
            browser.get('/avalanche/bulletins/CH-1112/pdf', status=404)
        get.assert_not_called()
