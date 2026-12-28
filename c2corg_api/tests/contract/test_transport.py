from unittest import mock

import pytest

from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.tests.transport.test_web import (
    TODAY_ISO,
    map_line,
    map_stop,
    navitia_answers,
    no_cache,
    route_schedule,
    stop_schedule,
)
from c2corg_api.transport import navitia
from c2corg_api.web import transport as transport_web

STOP = ('GET', '/transport/stops/schedules')
LINE = ('GET', '/transport/lines/schedules')


@pytest.fixture(autouse=True)
def known_by_the_map(session):
    session.add_all(
        [map_stop('stop_area:TEST:9201', 'Gare de Chamonix'), map_line('line:A')]
    )
    session.commit()


@pytest.fixture(autouse=True)
def fake_navitia():
    """Navitia answers without being asked, and nothing is kept in Redis."""
    answers = navitia_answers(
        stop_schedules=[stop_schedule('A', 'line:A', ['0605', '1700'])],
        route_schedules=[
            route_schedule(
                'Le Fayet',
                [('TEST:9201', 'Gare de Chamonix'), ('TEST:9202', 'Les Houches')],
                [['0605', '0620']],
            )
        ],
    )
    with (
        mock.patch.object(navitia, 'get_json', answers),
        mock.patch.object(transport_web, 'cached', no_cache),
    ):
        yield


class TestTransportStopSchedules:
    @contract(STOP)
    def test_stop(self, browser):
        response = browser.get(
            '/transport/stops/schedules',
            params={
                'date': TODAY_ISO,
                'navitia_id': 'stop_area:TEST:9201',
            },
        )
        check_snapshot('transport_stop_schedules', response)

    @contract(STOP)
    def test_invalid_date(self, browser):
        response = browser.get(
            '/transport/stops/schedules',
            params={
                'navitia_id': 'stop_area:TEST:9201',
                'date': '2000-01-01',
            },
            status=400,
        )
        check_snapshot('transport_stop_schedules_invalid_date', response)


class TestTransportLineSchedules:
    @contract(LINE)
    def test_line(self, browser):
        response = browser.get(
            '/transport/lines/schedules',
            params={
                'date': TODAY_ISO,
                'navitia_id': 'line:A',
            },
        )
        check_snapshot('transport_line_schedules', response)

    @contract(LINE)
    def test_unknown_line(self, browser):
        response = browser.get(
            '/transport/lines/schedules',
            params={'date': TODAY_ISO, 'navitia_id': 'line:GONE'},
            status=404,
        )
        check_snapshot('transport_line_schedules_unknown', response)
