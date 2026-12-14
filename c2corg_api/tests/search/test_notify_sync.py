import logging
import os

import pytest

from c2corg_api.models import DBSession, commit_or_rollback
from c2corg_api.search.notify_sync import (
    notify_es_syncer,
    run_on_successful_transaction,
)
from c2corg_api.tests import assert_not_notified_es, assert_notified_es


@pytest.fixture
def session(db_connection):
    # the session of the views, bound to the connection of the test
    yield DBSession()
    DBSession.remove()


class TestRunOnSuccessfulTransaction:
    def test_run_after_the_commit(self, session):
        calls = []
        run_on_successful_transaction(lambda: calls.append('run'))
        assert calls == []
        session.commit()
        assert calls == ['run']
        # once only
        session.commit()
        assert calls == ['run']

    def test_dropped_on_rollback(self, session, caplog):
        calls = []
        run_on_successful_transaction(lambda: calls.append('run'))
        with caplog.at_level(logging.WARNING):
            session.rollback()
        session.commit()
        assert calls == []
        assert 'not run because transaction was not successful' in caplog.text

    def test_failure_is_logged(self, session, caplog):
        def fail():
            raise RuntimeError('queue down')

        calls = []
        run_on_successful_transaction(fail)
        run_on_successful_transaction(lambda: calls.append('run'))
        with caplog.at_level(logging.ERROR):
            session.commit()
        # the commit stands, the other operations still run
        assert calls == ['run']
        assert 'Scheduled operation failed' in caplog.text


class TestCommitOrRollback:
    def test_commit(self, session):
        calls = []
        run_on_successful_transaction(lambda: calls.append('run'))
        with commit_or_rollback(session):
            pass
        assert calls == ['run']

    def test_rollback_on_error(self, session):
        calls = []
        run_on_successful_transaction(lambda: calls.append('run'))
        with pytest.raises(ValueError), commit_or_rollback(session):
            raise ValueError
        assert calls == []


def _open_sockets_and_polls():
    """Count the sockets and epoll descriptors of this process."""
    count = 0
    for fd in os.listdir('/proc/self/fd'):
        try:
            target = os.readlink(f'/proc/self/fd/{fd}')
        except OSError:
            # the descriptor of the listing itself, closed meanwhile
            continue
        count += target.startswith(('socket:', 'anon_inode:'))
    return count


@pytest.mark.skipif(not os.path.isdir('/proc/self/fd'), reason='needs /proc')
class TestNotifyEsSyncer:
    def test_notified_after_the_commit(self, session, queue_config):
        notify_es_syncer(queue_config)
        assert_not_notified_es(queue_config)
        session.commit()
        assert_notified_es(queue_config)

    def test_no_connection_left_open(self, session, queue_config):
        # the API workers ran out of descriptors with the pool of kombu, which
        # kept connections to Redis (an epoll and 2 sockets each) open
        notify_es_syncer(queue_config)
        session.commit()
        assert_notified_es(queue_config)
        before = _open_sockets_and_polls()
        for _ in range(30):
            notify_es_syncer(queue_config)
            session.commit()
            assert_notified_es(queue_config)
        assert _open_sockets_and_polls() <= before
