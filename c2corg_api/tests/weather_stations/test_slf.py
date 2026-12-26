"""The harvesters of the SLF, on answers cut from the real ones.

data/slf_imis_*: ADE2 (a snow station with a rain gauge), BOG4 (a snow station
without wind then, nor daily new snow) and VSC1 (a wind station), the night of
25 to 26 December 2026. data/slf_study_plot_*: 1GS0, 3SW0, 1AD0 and 6BE0
(230 m).
"""

import json
from unittest.mock import patch

import pytest
import requests

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import Payload, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import feeds, slf

NOW = utc(2026, 12, 26, 1, 10)
MIDNIGHT = utc(2026, 12, 26)
IMIS = ('stations', 'measurements', 'precipitation', 'daily_snow')
PLOTS = ('stations', 'measurements')


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def files(kind, names):
    return {name: providers.content(f'slf_{kind}_{name}.json') for name in names}


def data(kind='imis', names=IMIS):
    return {name: json.loads(part) for name, part in files(kind, names).items()}


def payload(found):
    return Payload(json.dumps(found).encode())


def store_imis(session, found=None, settings=None):
    harvester = slf.SlfImisHarvester(settings)
    return harvester.store(session, 'imis', payload(found or data()))


def records(found, name, code, time):
    return next(
        r
        for r in found[name]
        if r['station_code'] == code and r['measure_date'].startswith(time)
    )


def test_stations(db_session):
    stored = store_imis(db_session)
    assert stored.state == {'stations': 3}
    found = providers.stations(db_session, 'slf')
    assert set(found) == {'ADE2', 'BOG4', 'VSC1'}
    station = found['ADE2']
    assert (station.id, station.name, station.country) == (
        'slf:ADE2',
        'Engstligenalp',
        'CH',
    )
    assert (station.elevation, station.kind, station.network) == (
        2304,
        'automatic',
        None,
    )
    assert station.license == 'CC BY 4.0'
    assert 'www.slf.ch' in station.attribution
    assert station.extra == {'canton_code': 'BE', 'type': 'SNOW_FLAT'}
    assert station.sensors == [
        'humidity',
        'precipitation',
        'snow_depth',
        'temperature',
        'wind',
    ]
    assert found['VSC1'].sensors == ['humidity', 'temperature', 'wind']
    assert found['BOG4'].sensors == ['humidity', 'snow_depth', 'temperature']


def without(found, name, code, after):
    """Leave out of a file the records of a station after a time."""
    found[name] = [
        r
        for r in found[name]
        if r['station_code'] != code or r['measure_date'] <= after
    ]
    return found


@pytest.mark.parametrize('name', ['measurements', 'precipitation'])
def test_an_hour_waits_for_both_series(db_session, name):
    # one file has reached 01:00, the other not yet
    store_imis(db_session, without(data(), name, 'ADE2', '2026-12-26T00:50:00Z'))
    assert sorted(providers.observations(db_session, 'slf:ADE2')) == [MIDNIGHT]
    # the other stations do not wait for this one
    assert utc(2026, 12, 26, 1) in providers.observations(db_session, 'slf:BOG4')
    store_imis(db_session)
    row = providers.observations(db_session, 'slf:ADE2')[utc(2026, 12, 26, 1)]
    assert row.temperature is not None and row.precipitation_1h is not None


def test_a_stopped_series_is_not_waited_for(db_session):
    found = without(data(), 'precipitation', 'ADE2', '2026-12-25T22:50:00Z')
    store_imis(db_session, found)
    rows = providers.observations(db_session, 'slf:ADE2')
    assert sorted(rows) == [MIDNIGHT, utc(2026, 12, 26, 1)]
    assert rows[utc(2026, 12, 26, 1)].precipitation_1h is None


def test_one_row_an_hour(db_session):
    store_imis(db_session)
    rows = providers.observations(db_session, 'slf:ADE2')
    # the files start at 22:30 and 22:20: the first hour entirely in both
    assert sorted(rows) == [MIDNIGHT, utc(2026, 12, 26, 1)]
    found = data()
    before = records(found, 'measurements', 'ADE2', '2026-12-25T23:30')
    at = records(found, 'measurements', 'ADE2', '2026-12-26T00:00')
    row = rows[MIDNIGHT]
    assert row.snow_depth == pytest.approx(at['HS'])
    assert row.temperature == pytest.approx(at['TA_30MIN_MEAN'])
    assert row.humidity == pytest.approx(at['RH_30MIN_MEAN'])
    assert row.wind_speed == pytest.approx(at['VW_30MIN_MEAN'])
    assert row.wind_direction == round(at['DW_30MIN_MEAN'])
    # of the two half hours
    assert row.wind_gust == pytest.approx(
        max(at['VW_30MIN_MAX'], before['VW_30MIN_MAX'])
    )
    assert row.temperature_min == pytest.approx(
        min(at['TA_30MIN_MEAN'], before['TA_30MIN_MEAN'])
    )
    assert row.temperature_max == pytest.approx(
        max(at['TA_30MIN_MEAN'], before['TA_30MIN_MEAN'])
    )
    assert row.precipitation_1h == 0
    assert row.new_snow is None
    # the daily snow is modelled: not a column
    assert row.extra['daily_snow'] == {'HS': 80.0, 'HN_1D': 0.0}
    assert rows[utc(2026, 12, 26, 1)].extra.get('daily_snow') is None


def test_nothing_lost(db_session):
    """Every field of the reading at the hour is in a column or in `extra`."""
    store_imis(db_session)
    found = data()
    for record in found['measurements']:
        if record['measure_date'] != '2026-12-26T00:00:00Z':
            continue
        row = providers.observations(db_session, f'slf:{record["station_code"]}')[
            MIDNIGHT
        ]
        for name, value in record.items():
            if name in slf.KEYS or value is None:
                continue
            if name in row.extra:
                assert row.extra[name] == value
                continue
            column = getattr(row, slf.COLUMNS[name])
            if name == 'VW_30MIN_MAX':
                # the largest of the hour
                assert column >= value - 1e-6
            elif name == 'DW_30MIN_MEAN':
                assert column == value
            else:
                assert column == pytest.approx(value), name


def test_precipitation_summed_when_the_hour_is_whole(db_session):
    found = data()
    for i, time in enumerate(('00:10', '00:20', '00:30', '00:40', '00:50', '01:00')):
        record = records(found, 'precipitation', 'ADE2', f'2026-12-26T{time}')
        record['RR_10MIN_SUM'] = 0.1 * (i + 1)
    store_imis(db_session, found)
    hour = utc(2026, 12, 26, 1)
    assert providers.observations(db_session, 'slf:ADE2')[hour].precipitation_1h == (
        pytest.approx(2.1)
    )
    # one interval missing: no sum
    found['precipitation'].remove(
        records(found, 'precipitation', 'ADE2', '2026-12-26T00:30')
    )
    store_imis(db_session, found)
    row = providers.observations(db_session, 'slf:ADE2')[hour]
    assert row.precipitation_1h is None


def test_a_later_window_keeps_the_hours_it_only_partly_covers(db_session):
    store_imis(db_session)
    first = providers.observations(db_session, 'slf:ADE2')[MIDNIGHT]
    kept = (first.wind_gust, first.temperature_min, first.precipitation_1h)
    later = data()
    for name in ('measurements', 'precipitation'):
        later[name] = [
            r for r in later[name] if r['measure_date'] >= '2026-12-25T23:40'
        ]
    store_imis(db_session, later)
    row = providers.observations(db_session, 'slf:ADE2')[MIDNIGHT]
    assert (row.wind_gust, row.temperature_min, row.precipitation_1h) == kept


def test_a_station_below_is_left_out_and_a_silent_sensor_stays(db_session):
    found = data()
    found['stations'].append(
        {**found['stations'][0], 'code': 'LOW1', 'elevation': 799.0}
    )
    store_imis(db_session, found)
    assert 'LOW1' not in providers.stations(db_session, 'slf')
    for record in found['measurements']:
        record['VW_30MIN_MEAN' if record['station_code'] == 'ADE2' else 'x'] = None
    store_imis(db_session, found)
    assert 'wind' in providers.stations(db_session, 'slf')['ADE2'].sensors


def test_a_subset(db_session):
    store_imis(db_session, settings={'weather_stations.slf.stations': 'VSC1'})
    assert set(providers.stations(db_session, 'slf')) == {'VSC1'}


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        (lambda d: d.update(stations=[]), 'no station'),
        (lambda d: d.update(measurements=[]), 'in the measurements'),
        (lambda d: d.update(precipitation=[]), 'in the precipitation'),
        # a field renamed
        (
            lambda d: [r.update(TA=r.pop('TA_30MIN_MEAN')) for r in d['measurements']],
            'TA_30MIN_MEAN',
        ),
    ],
)
def test_a_broken_feed(db_session, change, message):
    found = data()
    change(found)
    with pytest.raises(ValueError, match=message):
        store_imis(db_session, found)
    assert not providers.stations(db_session, 'slf')


def test_a_list_halved(db_session):
    harvester = slf.SlfImisHarvester()
    db_session.add(
        HarvestSource(
            id=harvester.source_id('imis'),
            harvester=harvester.name,
            next_run_at=NOW,
            state={'stations': 207},
        )
    )
    db_session.flush()
    with pytest.raises(ValueError, match='207 before'):
        store_imis(db_session)


def test_study_plots(db_session, monkeypatch):
    providers.freeze(monkeypatch, utc(2026, 12, 26, 7))
    harvester = slf.SlfStudyPlotHarvester()
    found = data('study_plot', PLOTS)
    assert harvester.store(db_session, 'study_plot', payload(found)).published
    stations = providers.stations(db_session, 'slf')
    # 6BE0 is at 230 m
    assert set(stations) == {'1AD0', '1GS0', '3SW0'}
    assert stations['3SW0'].kind == 'manual'
    assert stations['3SW0'].sensors == ['snow_depth']
    (row,) = providers.observations(db_session, 'slf:3SW0').values()
    assert row.time == utc(2026, 12, 26, 6)
    assert (row.snow_depth, row.new_snow, row.new_snow_hours) == (32, 0, 24)
    assert row.extra == {'HNW_1D': 1.0}


@pytest.mark.parametrize('kept', [1, 0])
def test_study_plots_close_at_the_end_of_the_season(db_session, monkeypatch, kept):
    """The list is of the plots observed: it may halve or empty."""
    providers.freeze(monkeypatch, utc(2026, 12, 26, 7))
    harvester = slf.SlfStudyPlotHarvester()
    found = data('study_plot', PLOTS)
    db_session.add(
        HarvestSource(
            id=harvester.source_id('study_plot'),
            harvester=harvester.name,
            next_run_at=NOW,
            state={'stations': 100},
        )
    )
    db_session.flush()
    closed = {**found, 'stations': found['stations'][:kept], 'measurements': []}
    harvester.store(db_session, 'study_plot', payload(closed))


def test_study_plot_list_which_is_not_one(db_session):
    found = {**data('study_plot', PLOTS), 'stations': {}}
    with pytest.raises(ValueError, match='no list'):
        slf.SlfStudyPlotHarvester().store(db_session, 'study_plot', payload(found))


def test_no_study_plot_measurement_out_of_season(db_session):
    # no observer then, the stations stay
    found = {**data('study_plot', PLOTS), 'measurements': []}
    stored = slf.SlfStudyPlotHarvester().store(db_session, 'study_plot', payload(found))
    assert not stored.published
    assert providers.stations(db_session, 'slf')


def test_fetch():
    urls = {slf.IMIS_URLS[name]: part for name, part in files('imis', IMIS).items()}
    with patch.object(
        feeds.requests, 'get', side_effect=providers.answers(urls)
    ) as get:
        fetched = slf.SlfImisHarvester().fetch('imis', State(etag='"x"'))
    assert json.loads(fetched.content) == data()
    assert get.call_count == 4
    # one ETag can not speak for four files
    assert 'If-None-Match' not in get.call_args.kwargs['headers']
    del urls[slf.IMIS_URLS['daily_snow']]
    with patch.object(feeds.requests, 'get', side_effect=providers.answers(urls)):
        with pytest.raises(requests.HTTPError):
            slf.SlfImisHarvester().fetch('imis', State())


def test_harvested_by_the_runner(harvest_session, clock, monkeypatch):  # noqa: F811
    clock.now = utc(2026, 12, 26, 7)
    providers.freeze(monkeypatch, clock.now)
    urls = {slf.IMIS_URLS[name]: part for name, part in files('imis', IMIS).items()}
    urls |= {
        slf.STUDY_PLOT_URLS[name]: part
        for name, part in files('study_plot', PLOTS).items()
    }
    harvesters = [slf.SlfImisHarvester(), slf.SlfStudyPlotHarvester()]
    with patch.object(feeds.requests, 'get', side_effect=providers.answers(urls)):
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
    found = providers.sources(harvest_session)
    assert set(found) == {'weather.slf.imis:imis', 'weather.slf.study_plot:study_plot'}
    for source in found.values():
        assert (source.error_count, source.last_error) == (0, None)
    assert providers.stations(harvest_session, 'slf')


def test_the_requests():
    assert slf.SlfImisHarvester().keep_payloads_days == 0
    assert slf.SlfStudyPlotHarvester().keep_payloads_days <= 1
    assert slf.SlfImisHarvester().host('imis') == 'measurement-api.slf.ch'


def test_switched_off_by_default():
    providers.check_switched_off('slf', ['weather.slf.imis', 'weather.slf.study_plot'])
