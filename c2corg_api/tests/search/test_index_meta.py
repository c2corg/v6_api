import datetime
from unittest.mock import MagicMock

import pytest
from elasticsearch import NotFoundError

from c2corg_api.scripts import initializees
from c2corg_api.search import elasticsearch_config, index_meta, index_name, sync_status
from c2corg_api.search.index_meta import (
    ES_MAPPING_VERSION,
    MAPPING_VERSION_KEY,
    bootstrap_mapping_version,
    get_mapping_version,
    get_meta,
    update_meta,
)
from c2corg_api.tests.search import reset_search_index

WHEN = datetime.datetime(2026, 12, 1, 8, 30, tzinfo=datetime.UTC)


class FakeIndices:
    """The `_meta` handling of ES: `put_mapping(meta=...)` REPLACES the object."""

    def __init__(self, metas):
        self.metas = metas

    def get_mapping(self, index):
        names = index.split(',') if isinstance(index, str) else index
        return MagicMock(
            body={n: {'mappings': {'_meta': self.metas[n]}} for n in names}
        )

    def put_mapping(self, index, meta):
        self.metas[index] = meta


@pytest.fixture
def fake_es(monkeypatch):
    metas = {name: {} for name in ('c2corg_w', 'c2corg_r')}
    client = MagicMock()
    client.indices = FakeIndices(metas)
    monkeypatch.setitem(elasticsearch_config, 'client', client)
    monkeypatch.setitem(elasticsearch_config, 'index', 'c2corg')
    monkeypatch.setattr(index_meta, 'index_pattern', lambda: 'c2corg_w,c2corg_r')
    monkeypatch.setattr(sync_status, 'index_pattern', lambda: 'c2corg_w,c2corg_r')
    return metas


def test_sync_progress_keeps_the_mapping_version(fake_es):
    bootstrap_mapping_version()
    sync_status.set_last_update(WHEN)
    sync_status.set_last_update(WHEN + datetime.timedelta(minutes=5))

    assert get_mapping_version() == ES_MAPPING_VERSION
    assert sync_status.get_last_update() == WHEN + datetime.timedelta(minutes=5)


def test_mapping_version_keeps_the_sync_progress(fake_es):
    sync_status.set_last_update(WHEN)

    bootstrap_mapping_version()

    assert sync_status.get_last_update() == WHEN


def test_bootstrap_only_writes_the_missing_versions(fake_es):
    fake_es['c2corg_r'][MAPPING_VERSION_KEY] = 0
    assert bootstrap_mapping_version(7) == ['c2corg_w']
    assert fake_es['c2corg_w'][MAPPING_VERSION_KEY] == 7
    assert fake_es['c2corg_r'][MAPPING_VERSION_KEY] == 0
    # the lowest one
    assert get_mapping_version() == 0


def test_no_version(fake_es):
    assert get_mapping_version() is None
    update_meta({MAPPING_VERSION_KEY: 3}, 'c2corg_w')
    assert get_mapping_version() is None


def test_unknown_index_has_no_meta():
    assert get_meta('c2corg_no_such_index') == {}
    assert get_mapping_version('c2corg_no_such_index') is None


def test_created_indices_have_the_version_and_keep_it_when_synced(session):
    reset_search_index(session)
    # created with the version, filled (fill_index records the sync progress)
    assert get_mapping_version() == ES_MAPPING_VERSION
    sync_status.set_last_update(WHEN)

    assert get_mapping_version() == ES_MAPPING_VERSION
    assert sync_status.get_last_update() == WHEN
    meta = get_meta(index_name('w'))[index_name('w')]
    assert set(meta) == {MAPPING_VERSION_KEY, sync_status.META_KEY}


def test_bootstrap_of_a_live_index_without_version(session):
    reset_search_index(session)
    client = elasticsearch_config['client']
    for doc_type_index in get_meta():
        client.indices.put_mapping(
            index=doc_type_index, meta={sync_status.META_KEY: WHEN.isoformat()}
        )
    assert get_mapping_version() is None

    assert len(bootstrap_mapping_version()) == len(get_meta())

    assert get_mapping_version() == ES_MAPPING_VERSION
    assert sync_status.get_last_update() == WHEN


def test_new_index_is_created_with_the_version():
    client = MagicMock()
    initializees.create_type_index(client, 'c2corg_w_1', 'w')
    mappings = client.indices.create.call_args.kwargs['mappings']
    assert mappings['_meta'] == {MAPPING_VERSION_KEY: ES_MAPPING_VERSION}
    assert 'properties' in mappings


def test_update_of_a_missing_index_raises():
    with pytest.raises(NotFoundError):
        update_meta({MAPPING_VERSION_KEY: 1}, 'c2corg_no_such_index')


def test_update_of_a_missing_index_raises_with_the_fake(fake_es, monkeypatch):
    def get_mapping(index):
        raise NotFoundError('index_not_found', MagicMock(), {})

    monkeypatch.setattr(
        elasticsearch_config['client'].indices, 'get_mapping', get_mapping
    )
    with pytest.raises(NotFoundError):
        update_meta({MAPPING_VERSION_KEY: 1})
    with pytest.raises(NotFoundError):
        sync_status.set_last_update(WHEN)
    # reading is tolerant
    assert get_meta() == {}
    assert get_mapping_version() is None


def test_versions_that_disagree(fake_es):
    fake_es['c2corg_w'][MAPPING_VERSION_KEY] = 1
    fake_es['c2corg_r'][MAPPING_VERSION_KEY] = 2
    assert index_meta.get_mapping_versions() == {'c2corg_w': 1, 'c2corg_r': 2}
    assert get_mapping_version() == 1
