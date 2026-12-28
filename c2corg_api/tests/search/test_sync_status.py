import datetime

from c2corg_api.models import es_sync
from c2corg_api.scripts.es.sync import sync_es
from c2corg_api.search import index_name, sync_status
from c2corg_api.tests.search import reset_search_index


def test_progress_is_kept_in_the_indices(session):
    reset_search_index(session)
    when = datetime.datetime(2026, 12, 1, 8, 30, tzinfo=datetime.UTC)

    sync_status.set_last_update(when)

    assert sync_status.get_last_update() == when


def test_oldest_progress_of_the_indices(session):
    reset_search_index(session)
    when = datetime.datetime(2026, 12, 1, 8, 30, tzinfo=datetime.UTC)
    sync_status.set_last_update(when)

    sync_status.set_last_update(when - datetime.timedelta(hours=1), [index_name('w')])

    assert sync_status.get_last_update() == when - datetime.timedelta(hours=1)


def test_unknown_index_has_no_progress(session):
    assert sync_status.get_last_update('c2corg_no_such_index') is None


def test_sync_does_not_move_the_database_row(session):
    # another syncer (the other fleet, another cluster) keeps its own progress
    reset_search_index(session)
    old, _ = es_sync.get_status(session)
    in_the_past = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    es_sync.mark_as_updated(session, in_the_past)

    sync_es(session)

    assert es_sync.get_status(session)[0] == in_the_past
    assert sync_status.get_last_update() > in_the_past
    es_sync.mark_as_updated(session, old)
