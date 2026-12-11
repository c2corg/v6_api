"""The `_meta` of the mapping of the indices: what the indices say about themselves.

Two keys live there: the progress of the syncer (`c2corg_last_sync`, see
`sync_status`) and the version of the mapping (`c2corg_mapping_version`).

ElasticSearch REPLACES the whole `_meta` object at each `put_mapping`: writing
one key alone erases the others. Every write goes through `update_meta`, which
reads the `_meta` of each index and writes it back with the change merged in.
"""

from elasticsearch import NotFoundError

from c2corg_api.search import elasticsearch_config, index_pattern

# Version of the mapping (the files of search/es_mappings, the analyzers). Bump it
# in the PR of every mapping change that needs the indices to be rebuilt
# (`reindex_es`): a field that is added, removed, or whose type or analyzer changes
# does. A deployment is refused while the version of the live indices differs
# (`c2corg_api_preflight --check-es-mapping`).
#
# 2: the synonyms of the search analyzers, the `context`, `context_kind`,
# `content_<lang>` and `popularity` fields.
ES_MAPPING_VERSION = 2

MAPPING_VERSION_KEY = 'c2corg_mapping_version'


def get_meta(indices=None, missing_ok=True):
    """Return the `_meta` of each index: `{concrete index name: {key: value}}`.

    The given indices (names, aliases or a comma separated list), default: the
    served ones. If one does not exist: empty with `missing_ok`, else the
    `NotFoundError`.
    """
    client = elasticsearch_config['client']
    try:
        response = client.indices.get_mapping(index=indices or index_pattern())
    except NotFoundError:
        if not missing_ok:
            raise
        return {}
    return {
        name: dict(body.get('mappings', {}).get('_meta') or {})
        for name, body in response.body.items()
    }


def update_meta(updates, indices=None):
    """Set keys in the `_meta` of the indices, and keep the other ones.

    `indices`: as for `get_meta`. Raises `NotFoundError` if one does not exist: the
    progress or the version would be recorded nowhere.
    """
    client = elasticsearch_config['client']
    for name, meta in get_meta(indices, missing_ok=False).items():
        client.indices.put_mapping(index=name, meta={**meta, **updates})


def get_mapping_versions(indices=None):
    """Return `{index: version or None}` of the given indices (default: the served)."""
    return {
        name: None
        if meta.get(MAPPING_VERSION_KEY) is None
        else int(meta[MAPPING_VERSION_KEY])
        for name, meta in get_meta(indices).items()
    }


def get_mapping_version(indices=None):
    """Return the version of the mapping of the given indices (default: the served).

    The lowest one if they differ (`get_mapping_versions` tells); None if one of
    them has none, or does not exist.
    """
    versions = get_mapping_versions(indices)
    if None in versions.values():
        return None
    return min(versions.values(), default=None)


def bootstrap_mapping_version(version=ES_MAPPING_VERSION, indices=None):
    """Record the version in the indices that have none, without a reindex.

    For the indices created before the version existed, whose mapping is known
    to be the one of `version`. The indices that already have one are left
    alone. Returns the names of the indices written. Run it while the syncer is
    stopped, or right before the first deployment: it reads then writes the `_meta`,
    as the syncer does for its progress, and the two are not serialized.
    """
    written = []
    for name, meta in get_meta(indices).items():
        if MAPPING_VERSION_KEY not in meta:
            update_meta({MAPPING_VERSION_KEY: version}, name)
            written.append(name)
    return written
