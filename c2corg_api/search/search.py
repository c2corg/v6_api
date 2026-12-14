import logging

from elasticsearch.dsl.search import MultiSearch

from c2corg_api.search import (
    SCORE_SORT,
    create_search,
    get_text_query,
)
from c2corg_api.views.document_listings import get_documents

log = logging.getLogger(__name__)


def search_for_types(search_types, search_term, limit, lang):
    """Get results for all given types."""
    if not search_types:
        return {}

    document_id = try_to_parse_document_id(search_term)

    if document_id is not None:
        # search by document id for every type
        results_for_type = [([document_id], None)] * len(search_types)
    else:
        # search in ElasticSearch
        results_for_type = do_multi_search_for_types(
            search_types, search_term, limit, lang
        )

    # load the documents using the document ids returned from the search
    results = {}
    for search_type, result_for_type in zip(
        search_types, results_for_type, strict=True
    ):
        (key, get_documents_config) = search_type
        (document_ids, total) = result_for_type

        def search_documents(_, __, document_ids=document_ids, total=total):
            return document_ids, total

        results[key] = get_documents(
            get_documents_config, {'lang': lang}, search_documents
        )

    return results


def do_multi_search_for_types(search_types, search_term, limit, lang):
    """Search all document types in a single multi-search request.

    Executes a multi-search for all document types in a single request
    and returns a list of tuples (document_ids, total) containing the results
    for each type.
    """
    multi_search = MultiSearch()

    for search_type in search_types:
        (_, get_documents_config) = search_type
        search = (
            create_search(get_documents_config.document_type)
            .query(
                get_text_query(search_term, get_documents_config.document_type, lang)
            )
            .sort(*SCORE_SORT)
            .source(False)
            .extra(from_=0, size=limit, track_total_hits=True)
        )
        log.debug(
            f'Search filter for type {get_documents_config.document_type}: '
            f'{search.to_dict()}'
        )
        multi_search = multi_search.add(search)

    responses = multi_search.execute()

    results_for_type = []
    for response in responses:
        # only requesting the document ids from ES
        document_ids = [int(doc.meta.id) for doc in response]
        total = response.hits.total.value
        results_for_type.append((document_ids, total))
    return results_for_type


def try_to_parse_document_id(search_term):
    try:
        return int(search_term)
    except ValueError, TypeError:
        return None
