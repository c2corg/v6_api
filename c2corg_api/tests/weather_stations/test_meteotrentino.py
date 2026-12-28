"""The harvesters of Meteotrentino, on answers cut from the real ones.

data/meteotrentino_stations.xml: Passo Tonale (T0360, 1875 m), Mezzana (T0071,
905 m, no snow sensor), Lavarone (T0032, 1155 m, temperature and rain only),
Ala Maso Le Pozze (170 m) and a station which stopped. Their values of
26 December 2026 from 16:45 to 18:15 (UTC+1). meteotrentino_plots.json and
meteotrentino_readings.xml: five snow plots, and seven of their readings, with
codes of `hn`.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from defusedxml.common import DefusedXmlException

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import NotModified, Payload, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import feeds
from c2corg_api.weather_stations import meteotrentino as mt

NOW = utc(2026, 12, 26, 20)
# 18:00 in Trento
HOUR = utc(2026, 12, 26, 17)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def stations_xml():
    return providers.content('meteotrentino_stations.xml')


def data_xml(code):
    return providers.content(f'meteotrentino_{code}.xml')


def plots_payload(plots=None, readings=None):
    plots = plots or providers.content('meteotrentino_plots.json')
    readings = readings or providers.content('meteotrentino_readings.xml')
    return Payload(
        mt.json.dumps({'plots': plots.decode(), 'readings': readings.decode()}).encode()
    )


def store_list(session):
    """Store the list, as the runner does with its state."""
    harvester = mt.MeteotrentinoStationsHarvester()
    stored = harvester.store(session, 'list', Payload(stations_xml()))
    source = harvester.source_id('list')
    session.merge(
        HarvestSource(
            id=source,
            harvester=harvester.name,
            state=stored.state,
            next_run_at=NOW,
        )
    )
    session.flush()
    return stored


def store_data(session, code, content=None, settings=None):
    harvester = mt.MeteotrentinoObservationsHarvester(settings)
    return harvester.store(session, code, Payload(content or data_xml(code)))


def store_plots(session, content=None):
    harvester = mt.MeteotrentinoSnowPlotsHarvester()
    return harvester.store(session, 'snow_plots', content or plots_payload())


def found(session):
    return providers.stations(session, 'meteotrentino')


def observed(session, code):
    return providers.observations(session, f'meteotrentino:{code}')


def test_list(db_session):
    stored = store_list(db_session)
    # active and from 800 m up, whatever they measure
    assert sorted(stored.state['stations']) == ['T0032', 'T0071', 'T0360']
    assert found(db_session) == {}


def test_station_with_snow_and_wind(db_session):
    store_list(db_session)
    stored = store_data(db_session, 'T0360')
    assert stored.published
    assert stored.state == {}
    station = found(db_session)['T0360']
    assert (station.name, station.country, station.elevation, station.kind) == (
        'Passo Tonale',
        'IT',
        1875,
        'automatic',
    )
    assert (station.attribution, station.license) == (
        'Meteotrentino - Provincia autonoma di Trento',
        'CC BY 4.0',
    )
    assert station.sensors == [
        'humidity',
        'precipitation',
        'snow_depth',
        'temperature',
        'wind',
    ]
    rows = observed(db_session, 'T0360')
    # only the hour wholly in the file: 17:00 to 18:00 local
    assert list(rows) == [HOUR]
    row = rows[HOUR]
    assert (row.snow_depth, row.temperature, row.humidity) == (61, 4.8, 44)
    assert (row.wind_speed, row.wind_direction) == (3.5, 274)
    # the largest of the hour; its direction is not given
    assert (row.wind_gust, row.wind_gust_direction) == (7, None)
    assert (row.temperature_min, row.temperature_max) == (3.5, 4.8)
    assert row.precipitation_1h == 0
    assert row.extra == {'global_radiation': 0}
    assert not row.suspect


def test_station_with_wind_only(db_session):
    store_list(db_session)
    store_data(db_session, 'T0071')
    station = found(db_session)['T0071']
    assert 'snow_depth' not in station.sensors
    assert observed(db_session, 'T0071')[HOUR].wind_gust == 2.9
    # a snow sensor silent since is still one
    store_data(db_session, 'T0360')
    silent = data_xml('T0360').replace(b'snow_depth ', b'unknown ')
    silent = silent.replace(b'</snow_depth>', b'</unknown>')
    store_data(db_session, 'T0360', silent)
    assert 'snow_depth' in found(db_session)['T0360'].sensors
    assert observed(db_session, 'T0360')[HOUR].extra['unknown'] == 61


def test_station_without_snow_wind_nor_rain_gauge(db_session):
    """Not stored, and asked again a day later only."""
    store_list(db_session)
    head, _, tail = data_xml('T0032').partition(b'<precipitation_list>')
    content = head + tail.partition(b'</precipitation_list>')[2]
    stored = store_data(db_session, 'T0032', content)
    assert stored.state == {'nothing': NOW.isoformat()}
    assert found(db_session) == {}
    harvester = mt.MeteotrentinoObservationsHarvester()
    with patch.object(feeds.requests, 'get') as get:
        with pytest.raises(NotModified):
            harvester.fetch('T0032', State(data=stored.state))
        get.assert_not_called()
        get.return_value = providers.response(data_xml('T0032'))
        yesterday = {'nothing': (NOW - timedelta(days=1)).isoformat()}
        assert harvester.fetch('T0032', State(data=yesterday)).content


def test_precipitation_needs_the_four_quarters(db_session):
    store_list(db_session)
    content = data_xml('T0360')
    missing = content.replace(
        b'2026-12-26T17:30:00+01</date>\n      <value>0</value>',
        b'2026-12-26T17:30:00+01</date>\n      <value></value>',
    )
    assert missing != content
    store_data(db_session, 'T0360', missing)
    assert observed(db_session, 'T0360')[HOUR].precipitation_1h is None


@pytest.mark.parametrize(
    'content',
    [
        b'<html>maintenance</html>',
        b'not xml',
        b'<ArrayOfPointOfMeasureInfo xmlns="http://www.meteotrentino.it/"/>',
    ],
)
def test_broken_station_file(db_session, content):
    store_list(db_session)
    with pytest.raises((ValueError, SyntaxError)):
        store_data(db_session, 'T0360', content)


def test_other_units(db_session):
    store_list(db_session)
    content = data_xml('T0360').replace(b'UM_speed="m/s"', b'UM_speed="km/h"')
    with pytest.raises(ValueError, match='wind10m'):
        store_data(db_session, 'T0360', content)


def test_entities_are_refused():
    content = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
        b'<ArrayOfPointOfMeasureInfo xmlns="http://www.meteotrentino.it/">'
        b'&a;</ArrayOfPointOfMeasureInfo>'
    )
    with pytest.raises(DefusedXmlException):
        mt.listed_stations(content)


def test_broken_list(db_session):
    store_list(db_session)
    harvester = mt.MeteotrentinoStationsHarvester()
    for content in (
        b'<ArrayOfPointOfMeasureInfo xmlns="http://www.meteotrentino.it/"/>',
        stations_xml().replace(b'elevation', b'height'),
    ):
        with pytest.raises(ValueError, match='meteotrentino'):
            harvester.store(db_session, 'list', Payload(content))


def test_snow_plots(db_session):
    stored = store_plots(db_session)
    assert stored.published
    assert stored.state == {'stations': 5}
    station = found(db_session)['1PEI']
    assert (station.kind, station.elevation) == ('manual', 1985)
    assert station.sensors == ['snow_depth', 'temperature']
    (time, row), *others = observed(db_session, '1PEI').items()
    assert not others
    # 10:00 in Trento
    assert time == utc(2026, 12, 26, 9)
    assert (row.snow_depth, row.new_snow, row.new_snow_hours) == (72, 0, 24)
    assert row.temperature == 4
    assert (row.temperature_min, row.temperature_max) == (None, None)
    # `fi` is `///`: not noted; the others as written, or as numbers
    assert 'fi' not in row.extra
    assert row.extra['tmin'] == -2
    assert row.extra['pr'] == '011'
    assert row.extra['ww'] == '00'


@pytest.mark.parametrize(
    ('code', 'moment', 'depth', 'new_snow', 'raw'),
    [
        # 15 cm with rain
        ('26SP', utc(2026, 12, 21, 7, 20), 64, 15, '815'),
        # 7 cm with rain
        ('35VC', utc(2026, 12, 25, 7, 31), 80, 7, '807'),
        # rain, no new snow measured
        ('11AN', utc(2026, 12, 21, 7), 0, None, '899'),
        # traces
        ('25TO', utc(2026, 12, 25, 7, 30), 83, None, '999'),
    ],
)
def test_codes_of_new_snow(db_session, code, moment, depth, new_snow, raw):
    store_plots(db_session)
    row = observed(db_session, code)[moment]
    assert (row.snow_depth, row.new_snow) == (depth, new_snow)
    assert row.new_snow_hours == (None if new_snow is None else 24)
    assert row.extra['hn'] == int(raw)


@pytest.mark.parametrize(
    ('text', 'depth'), [('999', None), ('815', None), ('000', 0), ('///', None)]
)
def test_codes_are_not_depths(text, depth):
    fields = {'dataMis': '26/12/2026 00:00:00', 'oraDB': '800', 'hs': text}
    row = mt.observation_of('meteotrentino:x', fields)
    assert row.snow_depth == depth
    if depth is None and text != '///':
        assert row.extra == {'hs': int(text)}


@pytest.mark.parametrize(
    ('day', 'written', 'expected'),
    [
        ('26/12/2026 00:00:00', '1000', utc(2026, 12, 26, 9)),
        ('26/12/2026 00:00:00', '700', utc(2026, 12, 26, 6)),
        ('14/04/2026 00:00:00', '800', utc(2026, 4, 14, 6)),
        ('26/12/2026 00:00:00', '', None),
        ('26/12/2026 00:00:00', '2500', None),
        ('', '800', None),
    ],
)
def test_reading_times(day, written, expected):
    assert mt.reading_time({'dataMis': day, 'oraDB': written}) == expected


def test_reading_ahead_of_time(db_session, monkeypatch):
    providers.freeze(monkeypatch, utc(2026, 12, 26, 7))
    store_plots(db_session)
    assert observed(db_session, '1PEI') == {}
    assert observed(db_session, '26SP')


def test_no_reading_out_of_season(db_session):
    empty = b'<ArrayOfRilievo_neve xmlns="http://www.meteotrentino.it/"/>'
    assert not store_plots(db_session, plots_payload(readings=empty)).published
    assert len(found(db_session)) == 5


@pytest.mark.parametrize(
    'content',
    [
        plots_payload(plots=b'{"listacampineve": []}'),
        plots_payload(readings=b'<html>maintenance</html>'),
        Payload(b'<html>maintenance</html>'),
    ],
)
def test_broken_snow_plots(db_session, content):
    store_plots(db_session)
    with pytest.raises((ValueError, SyntaxError)):
        store_plots(db_session, content)
    assert len(found(db_session)) == 5


def test_subset(db_session):
    store_list(db_session)
    settings = {'weather_stations.meteotrentino.stations': 'T0071,1PEI'}
    store_data(db_session, 'T0360', settings=settings)
    store_data(db_session, 'T0071', settings=settings)
    mt.MeteotrentinoSnowPlotsHarvester(settings).store(
        db_session, 'snow_plots', plots_payload()
    )
    assert set(found(db_session)) == {'T0071', '1PEI'}


def test_sources_of_the_list(harvest_session, clock):  # noqa: F811
    listing = mt.MeteotrentinoStationsHarvester()
    observations = mt.MeteotrentinoObservationsHarvester()
    runner.sync_sources(harvest_session, [listing, observations])
    assert observations.sources() == []
    with patch.object(feeds.requests, 'get') as get:
        get.return_value = providers.response(stations_xml())
        runner.run_source(listing, listing.source_id('list'), State())
    assert observations.sources() == ['T0032', 'T0071', 'T0360']


def test_switched_off():
    providers.check_switched_off(
        'meteotrentino',
        [
            'weather.meteotrentino.stations',
            'weather.meteotrentino.observations',
            'weather.meteotrentino.snow_plots',
        ],
    )
