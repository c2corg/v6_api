from c2corg_api.scripts import initializees
from c2corg_api.scripts.es.fill_index import fill_index
from c2corg_api.search import (
    elasticsearch_config,
    index_name,
    index_pattern,
    search_documents,
)
from c2corg_api.search.index_meta import ES_MAPPING_VERSION, MAPPING_VERSION_KEY


def reset_search_index(session):
    """Empty the indices, as just created, and fill them from the database."""
    # Emptied rather than dropped and created again: creating the indices
    # (one per document type) took about 3 s, for each test calling this.
    # An emptied index is left as created: no document, and the `_meta` it is
    # born with (tests change it: the sync progress, a missing version).
    client = elasticsearch_config['client']
    names = [index_name(doc_type) for doc_type in search_documents]
    if all(client.indices.exists(index=name) for name in names):
        client.delete_by_query(
            index=index_pattern(),
            query={'match_all': {}},
            conflicts='proceed',
            refresh=True,
        )
        for name in names:
            client.indices.put_mapping(
                index=name, meta={MAPPING_VERSION_KEY: ES_MAPPING_VERSION}
            )
    else:
        initializees.drop_index()
        initializees.setup_es()
    fill_index(session)
    force_search_index()


def force_search_index():
    """Force that the search index is updated."""
    elasticsearch_config['client'].indices.refresh(index=index_pattern())
