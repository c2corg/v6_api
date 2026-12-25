from datetime import UTC, datetime, timedelta

import pytest

from c2corg_api.harvest import runner
from c2corg_api.weather_stations import config, days
from c2corg_api.weather_stations.meteofrance import DEPARTMENTS

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


def test_chosen_sources():
    assert config.chosen({}, 'key', ['a', 'b']) == ['a', 'b']
    assert config.chosen({'key': ''}, 'key', ['a', 'b']) == ['a', 'b']
    assert config.chosen({'key': ' b , z'}, 'key', ['a', 'b']) == ['b']


def test_departments_setting():
    def sources(settings):
        by_name = {h.name: h for h in runner.harvesters(settings)}
        return by_name['weather.meteofrance'].sources()

    assert sources({}) == list(DEPARTMENTS)
    assert sources({'weather_stations.meteofrance.departments': '73'}) == ['73']


def test_retention_setting():
    assert config.retention({'weather_stations.retention_days': ''}) is None
    week = config.retention({'weather_stations.retention_days': '7'})
    assert week == timedelta(days=7)
    assert days.retention_start(NOW, week) == days.retention_start(NOW) + timedelta(
        days=23
    )


@pytest.mark.parametrize('value', ['-1', '0', '3'])
def test_retention_too_short(value):
    with pytest.raises(ValueError, match='under 4'):
        config.retention({'weather_stations.retention_days': value})
