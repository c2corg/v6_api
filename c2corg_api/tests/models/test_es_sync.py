from c2corg_api.models.es_sync import get_status, mark_as_updated


def test_get_status(session):
    # the syncer keeps its progress in the indices (search/sync_status.py):
    # the row is only read, as a starting point and for the database time
    _, date_now = get_status(session)
    assert date_now is not None


def test_mark_as_updated(session):
    _, date_now = get_status(session)
    mark_as_updated(session, date_now)

    last_update, _ = get_status(session)
    assert last_update == date_now
