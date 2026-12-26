"""What the tests of the open-data providers share.

Their data/<provider>_* files are cut from the real answers of 2026-12-26.
"""

import json
from datetime import UTC, datetime
from itertools import cycle
from pathlib import Path
from unittest.mock import Mock

import requests
from sqlalchemy import select

from c2corg_api.harvest import runner
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.models.weather_station import WeatherObservation, WeatherStation
from c2corg_api.weather_stations import feeds, store

DATA = Path(__file__).parent / 'data'
ROOT = Path(__file__).parents[3]


def content(name):
    return (DATA / name).read_bytes()


def document(name):
    return json.loads(content(name))


def freeze(monkeypatch, now):
    monkeypatch.setattr(store, '_now', lambda: now)
    monkeypatch.setattr(feeds, 'now', lambda: now)


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def response(data=b'', status=200, **headers):
    """Return a fake answer of requests.get(..., stream=True)."""
    answer = Mock(status_code=status, ok=status < 400, headers=headers)
    answer.__enter__ = Mock(return_value=answer)
    answer.__exit__ = Mock(return_value=False)
    # the body, then its end: again for each download of the same answer
    answer.raw.read1.side_effect = cycle([data, b''])
    if status >= 400:
        answer.raise_for_status.side_effect = requests.HTTPError(
            str(status), response=answer
        )
    return answer


def answers(files):
    """Return a `requests.get` answering {url: bytes}, 404 for the others."""

    def get(url, **kwargs):
        if url in files:
            return response(files[url])
        return response(status=404)

    return get


def stations(session, provider):
    session.expire_all()
    query = select(WeatherStation).where(WeatherStation.provider == provider)
    return {s.code: s for s in session.scalars(query)}


def observations(session, station):
    session.expire_all()
    query = select(WeatherObservation).where(WeatherObservation.station_id == station)
    return {row.time: row for row in session.scalars(query)}


def sources(session):
    session.expire_all()
    return {s.id: s for s in session.scalars(select(HarvestSource))}


def check_switched_off(provider, names):
    """Check the switch and the subset of a provider: off, and none, by default."""
    lines = (ROOT / 'config' / 'env.default').read_text().splitlines()
    defaults = dict(
        line.split('=', 1) for line in lines if '=' in line and not line.startswith('#')
    )
    switch = f'harvest_weather_{provider}_enabled'
    # said "false": an empty value would follow harvest.enabled, on in production
    assert defaults[switch] == '"false"'
    assert defaults[f'weather_{provider}_stations'] == '""'
    templates = (ROOT / 'common.ini.in').read_text().splitlines()
    key = f'harvest.weather.{provider}.enabled'
    assert f'{key} = {{{switch}}}' in templates
    subset = f'weather_stations.{provider}.stations'
    assert f'{subset} = {{weather_{provider}_stations}}' in templates
    registered = [h.name for h in runner.harvesters()]
    settings = {'harvest.enabled': 'true', key: 'false'}
    for name in names:
        assert name in registered
        assert not runner.harvest_enabled(settings, name)
