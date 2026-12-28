"""Progress of the ES syncer, kept in the indices it describes.

The syncer re-reads the database changes made since its last successful run.
That time used to be the single row of `es_sync_status`, in the database: every
syncer reading the database shared it, so two syncers feeding two clusters (an
Elasticsearch upgrade, a migration and its rollback) moved it for each other and
each skipped the changes the other had seen. It is now kept in the `_meta` of
the mapping of every index: a new index (fill_index, reindex) carries its own,
and a cluster never sees another one's progress. `es_sync_status` is only read
once, by a syncer whose indices do not have it yet (see `sync_es`).
"""

import datetime

from elasticsearch import NotFoundError

from c2corg_api.search import elasticsearch_config, index_meta, index_pattern

META_KEY = 'c2corg_last_sync'


def get_last_update(indices=None):
    """Return the time the given indices (default: the served ones) were synced to.

    The oldest one if they differ; None if one of them has none, or does not
    exist.
    """
    client = elasticsearch_config['client']
    try:
        response = client.indices.get_mapping(index=indices or index_pattern())
    except NotFoundError:
        return None
    times = []
    for body in response.body.values():
        value = body.get('mappings', {}).get('_meta', {}).get(META_KEY)
        if not value:
            return None
        times.append(datetime.datetime.fromisoformat(value))
    return min(times, default=None)


def set_last_update(when, indices=None):
    """Record that the given indices hold every change until `when`.

    Default: the served indices.
    """
    # not a bare put_mapping: it would erase the other keys of the `_meta` (the
    # version of the mapping, see search/index_meta.py)
    index_meta.update_meta({META_KEY: when.isoformat()}, indices)
