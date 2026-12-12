import logging

from elasticsearch_dsl.search import MultiSearch

from c2corg_api.search import (
    LEVEL_STRICT,
    SCORE_SORT,
    add_close_aggregation,
    create_search,
    get_text_query,
    level_of_response,
    relaxation_possible,
)
from c2corg_api.views.document_listings import get_documents

log = logging.getLogger(__name__)


def search_for_types(search_types, search_term, limit, lang):
    """Get results for all given types."""
    if not search_types:
        return {}

    document_id = try_to_parse_document_id(search_term)

    # search in ElasticSearch. A number is also a title ("2050" is a summit),
    # so the titles are searched too, without the document of that id: it is
    # added first below, even if ElasticSearch does not know it yet.
    results_for_type = do_multi_search_for_types(
        search_types, search_term, limit, lang, excluded_id=document_id
    )

    # load the documents using the document ids returned from the search
    results = {}
    for search_type, result_for_type in zip(
        search_types, results_for_type, strict=True
    ):
        (key, get_documents_config) = search_type
        (document_ids, total) = result_for_type

        def search_documents(
            base_query,
            base_total_query,
            document_ids=document_ids,
            total=total,
            clazz=get_documents_config.clazz,
        ):
            if document_id is None:
                return document_ids, total
            # a fresh document is in the database before it is indexed
            exists = (
                base_total_query.filter(clazz.document_id == document_id).first()
                is not None
            )
            if not exists:
                return document_ids, total
            return [document_id, *document_ids[: max(limit - 1, 0)]], total + 1

        results[key] = get_documents(
            get_documents_config, {'lang': lang}, search_documents
        )

    return results


def _text_search(document_type, search_term, limit, lang, level, excluded_id):
    search = create_search(document_type).query(
        get_text_query(search_term, document_type, lang, level)
    )
    if excluded_id is not None:
        search = search.exclude('ids', values=[str(excluded_id)])
    return (
        search.sort(*SCORE_SORT)
        .source(False)
        .extra(from_=0, size=limit, track_total_hits=True)
    )


def _read_responses(responses):
    return [
        ([int(doc.meta.id) for doc in response], response.hits.total.value)
        for response in responses
    ]


def do_multi_search_for_types(search_types, search_term, limit, lang, excluded_id=None):
    """Search all document types in a single multi-search request.

    Executes a multi-search for all document types in a single request
    and returns a list of tuples (document_ids, total) containing the results
    for each type. A type whose strict search finds nothing good is searched
    again, relaxed, in a second multi-search (see `relax_level`).
    """
    document_types = [config.document_type for _, config in search_types]
    check_relaxation = relaxation_possible(search_term)

    multi_search = MultiSearch()
    for document_type in document_types:
        search = _text_search(
            document_type, search_term, limit, lang, LEVEL_STRICT, excluded_id
        )
        if check_relaxation:
            add_close_aggregation(search, search_term)
        log.debug(f'Search filter for type {document_type}: {search.to_dict()}')
        multi_search = multi_search.add(search)

    responses = multi_search.execute()
    results_for_type = _read_responses(responses)
    if not check_relaxation:
        return results_for_type

    levels = {
        index: level
        for index, response in enumerate(responses)
        if (level := level_of_response(search_term, response)) > LEVEL_STRICT
    }
    if not levels:
        return results_for_type

    relaxed_search = MultiSearch()
    for index, level in levels.items():
        relaxed_search = relaxed_search.add(
            _text_search(
                document_types[index], search_term, limit, lang, level, excluded_id
            )
        )
    for index, result in zip(
        levels, _read_responses(relaxed_search.execute()), strict=True
    ):
        results_for_type[index] = result
    return results_for_type


def try_to_parse_document_id(search_term):
    try:
        return int(search_term)
    except ValueError, TypeError:
        return None
