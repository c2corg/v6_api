"""The engine of the scheduler (scripts.jobs.scheduler)."""

import pytest
from sqlalchemy import engine_from_config, text

from c2corg_api.scripts.jobs import scheduler
from c2corg_api.tests import settings


def test_a_transaction_left_idle_by_a_job_is_ended(test_database):
    # a job stuck between two statements must not keep its locks
    engine = engine_from_config(settings, 'sqlalchemy.', **scheduler.engine_options())
    try:
        with engine.connect() as connection:
            timeout = connection.execute(
                text('show idle_in_transaction_session_timeout')
            ).scalar()
    finally:
        engine.dispose()
    assert timeout == '10min'


class _Stopped(Exception):
    """Raised by the fake `signal.pause`: the end of the scheduler's loop."""


def _stop():
    raise _Stopped


def test_the_scheduler_uses_these_options(monkeypatch):
    built = {}

    def fake_engine(config, prefix, **options):
        built.update(options)
        return 'engine'

    monkeypatch.setattr(scheduler, 'setup_logging', lambda uri: None)
    monkeypatch.setattr(scheduler, 'get_appsettings', lambda uri, options: {})
    monkeypatch.setattr(scheduler, 'engine_from_config', fake_engine)
    monkeypatch.setattr(scheduler.DBSession, 'configure', lambda bind: None)
    monkeypatch.setattr(scheduler, 'configure_scheduler_from_config', lambda s: None)
    # main() waits for a signal forever (`while True: signal.pause()`): the fake
    # pause ends it, and no handler is installed in the process of the tests
    monkeypatch.setattr(scheduler.signal, 'signal', lambda signum, handler: None)
    monkeypatch.setattr(scheduler.signal, 'pause', _stop)
    with pytest.raises(_Stopped):
        scheduler.main(['scheduler', 'production.ini'])
    assert built == scheduler.engine_options()
