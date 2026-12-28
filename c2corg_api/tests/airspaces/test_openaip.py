"""The harvester of the openAIP airspaces (c2corg/c2c_ui#5359)."""

import json
import threading
from unittest.mock import Mock, patch

import pytest
import requests
from sqlalchemy import func, select

from c2corg_api.airspaces import openaip
from c2corg_api.airspaces.openaip import (
    FEET,
    FLIGHT_LEVEL,
    METER,
    OpenAipAirspacesHarvester,
    fetch_items,
    floor_ft,
    row_of,
    save,
)
from c2corg_api.harvest.harvester import Payload
from c2corg_api.models.airspace import Airspace

# around Annecy (WGS84), as openAIP gives a polygon
RING = [[6.0, 45.8], [6.3, 45.8], [6.3, 46.0], [6.0, 46.0], [6.0, 45.8]]
SQUARE = {'type': 'Polygon', 'coordinates': [RING]}
# a ring crossing itself: made valid as two triangles
BOWTIE_RING = [[6.0, 45.0], [6.1, 45.1], [6.1, 45.0], [6.0, 45.1], [6.0, 45.0]]
BOWTIE = {'type': 'Polygon', 'coordinates': [BOWTIE_RING]}
# a ring of aligned points: no area left once made valid
FLAT_RING = [[6.0, 45.0], [6.1, 45.0], [6.2, 45.0], [6.0, 45.0]]
FLAT = {'type': 'Polygon', 'coordinates': [FLAT_RING]}
LINE = {'type': 'LineString', 'coordinates': [[6.0, 45.0], [6.1, 45.1]]}


def limit(value, unit=FEET, datum=1):
    return {'value': value, 'unit': unit, 'referenceDatum': datum}


def airspace(_id='ctr-annecy', **values):
    return {
        '_id': _id,
        'name': 'ANNECY CTR',
        'type': 4,
        'icaoClass': 3,
        'country': 'FR',
        'lowerLimit': limit(0, FEET, 0),
        'upperLimit': limit(4500),
        'geometry': SQUARE,
        'updatedAt': '2026-11-27T08:12:00.000Z',
        **values,
    }


def payload(*items):
    return Payload(json.dumps(list(items)).encode())


def rows(session):
    query = select(Airspace).order_by(Airspace.country, Airspace.openaip_id)
    return session.scalars(query).all()


def answer(items, next_page=None, total=None):
    response = Mock(ok=True, status_code=200)
    response.json.return_value = {
        'page': 1,
        'limit': openaip.PAGE_LIMIT,
        'totalCount': len(items) if total is None else total,
        'totalPages': 1,
        'items': items,
        **({'nextPage': next_page} if next_page else {}),
    }
    return response


def test_sources_need_the_key(monkeypatch):
    harvester = OpenAipAirspacesHarvester()
    monkeypatch.delenv('OPENAIP_API_KEY', raising=False)
    assert harvester.sources() == []
    monkeypatch.setenv('OPENAIP_API_KEY', 'test-key')
    assert harvester.sources() == ['FR', 'CH', 'IT', 'AT', 'ES']
    assert harvester.host('FR') == 'api.core.openaip.net'
    assert harvester.keep_payloads_days == 0


@pytest.mark.parametrize(
    'value, feet',
    [
        (limit(4500, FEET), 4500),
        (limit(1000, METER), pytest.approx(3280.84, abs=0.01)),
        (limit(195, FLIGHT_LEVEL), 19500),
        (limit(0, FEET, 0), 0),
        ({'value': 10, 'unit': 9}, None),
        ({'value': 'SFC', 'unit': FEET}, None),
        ({}, None),
        (None, None),
    ],
)
def test_floor_ft(value, feet):
    assert floor_ft(value) == feet


def test_row_of_keeps_free_flight_types_below_fl195():
    row = row_of(airspace())
    assert row['openaip_id'] == 'ctr-annecy'
    assert (row['type'], row['icao_class']) == (4, 3)
    assert (row['lower_value'], row['lower_unit'], row['lower_datum']) == (0, 1, 0)
    assert (row['upper_value'], row['upper_unit'], row['upper_datum']) == (4500, 1, 1)
    assert row['source_updated_at'] == '2026-11-27T08:12:00+00:00'
    # a restricted area from FL115: kept
    assert row_of(airspace(type=1, lowerLimit=limit(115, FLIGHT_LEVEL)))
    # an unknown floor: kept
    assert row_of(airspace(lowerLimit=None))
    # a gliding sector, a drop zone, a Swiss LTA from FL130: kept
    assert row_of(airspace(type=21))
    assert row_of(airspace(type=28, lowerLimit=limit(0, FEET, 0)))
    assert row_of(airspace(type=34, lowerLimit=limit(130, FLIGHT_LEVEL)))
    # but not a Swiss LTA from FL195
    assert row_of(airspace(type=34, lowerLimit=limit(195, FLIGHT_LEVEL))) is None
    # a FIR, an airway: not kept
    assert row_of(airspace(type=10)) is None
    assert row_of(airspace(type=15)) is None
    # from FL195 up: not kept
    assert row_of(airspace(type=7, lowerLimit=limit(195, FLIGHT_LEVEL))) is None
    # no id, no geometry, not an object
    assert row_of(airspace(_id=None)) is None
    assert row_of(airspace(geometry=None)) is None
    assert row_of('ctr') is None
    # not an area
    assert row_of(airspace(geometry=LINE)) is None


def test_fetch_reads_every_page():
    pages = [
        answer([airspace('b')], next_page=2, total=2),
        answer([airspace('a')], total=2),
    ]
    with patch.object(openaip.requests, 'get', side_effect=pages) as get:
        items = fetch_items('FR', 'test-key')
    assert [item['_id'] for item in items] == ['b', 'a']
    first, second = get.call_args_list
    assert first.kwargs['params'] == {'country': 'FR', 'page': 1, 'limit': 1000}
    assert second.kwargs['params']['page'] == 2
    assert first.kwargs['headers'][openaip.KEY_HEADER] == 'test-key'
    assert first.kwargs['headers']['User-Agent'] == openaip.USER_AGENT


def test_fetch_stops_an_endless_answer(monkeypatch):
    monkeypatch.setattr(openaip, 'MAX_PAGES', 2)
    pages = [answer([airspace('a')], next_page=2), answer([], next_page=3)]
    get = patch.object(openaip.requests, 'get', side_effect=pages)
    with get, pytest.raises(ValueError):
        fetch_items('FR', 'test-key')


def test_fetch_refuses_an_incomplete_answer():
    first = answer([airspace('a')], next_page=2, total=2)
    # a page without its airspaces
    broken = Mock(ok=True, status_code=200)
    broken.json.return_value = {'page': 2}
    # fewer airspaces than announced
    short = answer([], total=2)
    # the first page again: two items, one airspace
    repeated = answer([airspace('a')], total=2)
    for second in (broken, short, repeated):
        get = patch.object(openaip.requests, 'get', side_effect=[first, second])
        with get, pytest.raises(ValueError):
            fetch_items('FR', 'test-key')


def test_fetch_passes_on_an_http_error():
    response = answer([])
    response.raise_for_status.side_effect = requests.HTTPError('429')
    get = patch.object(openaip.requests, 'get', return_value=response)
    with get, pytest.raises(requests.HTTPError):
        fetch_items('FR', 'test-key')
    response.close.assert_called_once()


def test_fetch_gives_up_a_slow_answer(monkeypatch):
    monkeypatch.setattr(openaip, 'FETCH_SECONDS', 0.2)
    released = threading.Event()

    def slow(*args, **kwargs):
        # an answer still coming in when the time is out
        released.wait(5)
        return answer([airspace('a')])

    try:
        get = patch.object(openaip.requests, 'get', side_effect=slow)
        with get, pytest.raises(ValueError, match='no answer within'):
            fetch_items('FR', 'test-key')
    finally:
        released.set()


def test_fetch_a_stable_payload(monkeypatch):
    monkeypatch.setenv('OPENAIP_API_KEY', 'test-key')
    harvester = OpenAipAirspacesHarvester()
    reversed_order = [airspace('b'), airspace('a')]
    with patch.object(openaip, 'fetch_items', return_value=reversed_order):
        one = harvester.fetch('FR', None)
    in_order = [airspace('a'), airspace('b')]
    with patch.object(openaip, 'fetch_items', return_value=in_order):
        other = harvester.fetch('FR', None)
    # the same airspaces in another order: the runner skips them
    assert one.sha256 == other.sha256
    assert [item['_id'] for item in json.loads(one.content)] == ['a', 'b']


def test_store_writes_updates_and_deletes(session):
    harvester = OpenAipAirspacesHarvester()
    tma = airspace('tma-geneve', name='GENEVE TMA', type=7, icaoClass=2)
    stored = harvester.store(session, 'FR', payload(airspace(), tma))
    assert stored.published
    stored_rows = rows(session)
    assert [(r.country, r.openaip_id, r.name) for r in stored_rows] == [
        ('FR', 'ctr-annecy', 'ANNECY CTR'),
        ('FR', 'tma-geneve', 'GENEVE TMA'),
    ]
    srid, kind = session.execute(
        select(func.ST_SRID(Airspace.geom), func.ST_GeometryType(Airspace.geom))
    ).first()
    assert (srid, kind) == (3857, 'ST_MultiPolygon')

    # the same airspaces: nothing written
    updated_at = stored_rows[0].updated_at
    assert not harvester.store(session, 'FR', payload(airspace(), tma)).published
    session.expire_all()
    assert rows(session)[0].updated_at == updated_at

    # the CTR raised, the TMA gone
    raised = airspace(upperLimit=limit(5500))
    assert harvester.store(session, 'FR', payload(raised)).published
    session.expire_all()
    left = [(r.openaip_id, r.upper_value) for r in rows(session)]
    assert left == [('ctr-annecy', 5500)]


def test_a_country_keeps_its_own_rows(session):
    # an airspace across the border, listed by both countries
    harvester = OpenAipAirspacesHarvester()
    border = airspace('ctr-geneve', name='GENEVE CTR', country=['CH', 'FR'])
    harvester.store(session, 'FR', payload(airspace(), border))
    harvester.store(session, 'CH', payload(border))
    # Switzerland no longer lists it: France still does
    harvester.store(session, 'CH', payload(airspace('ctr-zurich', name='ZURICH')))
    assert [(r.country, r.openaip_id) for r in rows(session)] == [
        ('CH', 'ctr-zurich'),
        ('FR', 'ctr-annecy'),
        ('FR', 'ctr-geneve'),
    ]


def test_save_listed_twice_and_invalid_rings(session):
    once = row_of(airspace())
    bowtie = row_of(airspace('r-bowtie', type=1, geometry=BOWTIE))
    assert save(session, 'FR', [once, once, bowtie]) is True
    assert [r.openaip_id for r in rows(session)] == ['ctr-annecy', 'r-bowtie']
    assert session.scalar(select(func.bool_and(func.ST_IsValid(Airspace.geom))))


@pytest.mark.parametrize(
    'content',
    [
        b'',
        b'<html>',
        b'{"items": []}',
        b'[]',
        # nothing of a kept type: not the end of the airspaces of a country
        json.dumps([airspace(type=10)]).encode(),
        # only lines, or only polygons without an area
        json.dumps([airspace('r-line', geometry=LINE)]).encode(),
        json.dumps([airspace('r-flat', geometry=FLAT)]).encode(),
    ],
)
def test_store_refuses_a_broken_answer(session, content):
    harvester = OpenAipAirspacesHarvester()
    harvester.store(session, 'FR', payload(airspace()))
    with pytest.raises(ValueError):
        harvester.store(session, 'FR', Payload(content))
    assert len(rows(session)) == 1


def test_store_checks_the_polygons_it_brings(session):
    harvester = OpenAipAirspacesHarvester()
    harvester.store(session, 'FR', payload(airspace(), airspace('r-other', type=1)))
    # an airspace already stored, now with no area: its old row must not
    # let the answer delete the other one
    with pytest.raises(ValueError):
        harvester.store(session, 'FR', payload(airspace(geometry=FLAT)))
    assert [r.openaip_id for r in rows(session)] == ['ctr-annecy', 'r-other']
