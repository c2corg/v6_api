import hashlib
import re

from elasticsearch import Elasticsearch
from elasticsearch.dsl import Search
from elasticsearch.dsl.connections import connections
from elasticsearch.dsl.query import (
    Bool,
    ConstantScore,
    FunctionScore,
    MultiMatch,
    Range,
    Term,
)
from kombu import Exchange, Queue
from kombu.connection import Connection

from c2corg_api.models.area import AREA_TYPE
from c2corg_api.models.article import ARTICLE_TYPE
from c2corg_api.models.book import BOOK_TYPE
from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.common.sortable_search_attributes import sortable_quality_types
from c2corg_api.models.image import IMAGE_TYPE
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.topo_map import MAP_TYPE
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE
from c2corg_api.models.xreport import XREPORT_TYPE
from c2corg_api.search.generic_words import is_generic, is_small_word
from c2corg_api.search.mappings.area_mapping import SearchArea
from c2corg_api.search.mappings.article_mapping import SearchArticle
from c2corg_api.search.mappings.book_mapping import SearchBook
from c2corg_api.search.mappings.image_mapping import SearchImage
from c2corg_api.search.mappings.outing_mapping import SearchOuting
from c2corg_api.search.mappings.route_mapping import SearchRoute
from c2corg_api.search.mappings.topo_map_mapping import SearchTopoMap
from c2corg_api.search.mappings.user_mapping import SearchUser
from c2corg_api.search.mappings.waypoint_mapping import SearchWaypoint
from c2corg_api.search.mappings.xreport_mapping import SearchXreport

# the maximum number of documents that can be returned for each document type
SEARCH_LIMIT_MAX = 50

# the default limit value (how many documents are returned at once for each
# document type in a search request)
SEARCH_LIMIT_DEFAULT = 10

elasticsearch_config = {
    'client': None,
    'index': None,
    'host': None,
    'port': None,
}


def client_from_config(settings):
    user = settings.get('elasticsearch.user')
    passwd = settings.get('elasticsearch.passwd')
    scheme = settings.get('elasticsearch.scheme') or 'http'
    return Elasticsearch(
        [
            f'{scheme}://{settings["elasticsearch.host"]}:{settings["elasticsearch.port"]}'
        ],
        # ElasticSearch 8 refuses anonymous requests unless security is disabled
        basic_auth=(user, passwd or '') if user else None,
        connections_per_node=int(settings['elasticsearch.pool']),
    )


def configure_es_from_config(settings):
    client = client_from_config(settings)
    connections.add_connection('default', client)
    elasticsearch_config['client'] = client
    elasticsearch_config['index'] = settings['elasticsearch.index']
    elasticsearch_config['host'] = settings['elasticsearch.host']
    elasticsearch_config['port'] = int(settings['elasticsearch.port'])


def index_prefix():
    """Return the prefix shared by the indices, e.g. `c2corg`.

    The configured name may be given as a pattern (`c2corg_*`).
    """
    return elasticsearch_config['index'].rstrip('*').rstrip('_')


def index_name(document_type):
    """Return the name of the index of a document type, e.g. `c2corg_w`.

    Since ElasticSearch 6 an index holds a single mapping type, so there is
    one index per document type.
    """
    return f'{index_prefix()}_{document_type}'


def index_pattern():
    """Return the indices of all document types, to give to ElasticSearch.

    The names of the document types, not a wildcard: during a reindex the new
    indices (`c2corg_w_<timestamp>`) exist next to the ones being served, and
    must not be searched before they are switched in.
    """
    return ','.join(index_name(document_type) for document_type in search_documents)


def get_queue_config(settings):
    class QueueConfiguration:
        def __init__(self, settings):
            self.connection = Connection(
                settings['redis.url'], virtual_host=settings['redis.db_queue']
            )
            self.exchange = Exchange(settings['redis.exchange'], type='direct')
            self.queue = Queue(settings['redis.queue_es_sync'], self.exchange)

    return QueueConfiguration(settings)


def create_search(document_type):
    return Search(
        using=elasticsearch_config['client'],
        index=index_name(document_type),
    )


# any run of non-word characters (space, hyphen, colon, apostrophe, slash,
# ...) separates two "words", the same way the ES tokenizers used on the
# title fields would split them. This is what decides whether a search term
# like "Mont-Blanc" is treated as one word (typo-tolerant prefix search) or
# several (word-order-independent search) - counting literal spaces only
# would miss separators such as hyphens and treat "Mont-Blanc" as a single
# word.
_WORD_RE = re.compile(r'\w+', re.UNICODE)


# Relative weights of the clauses of the title query. They only need to keep
# this order: whole word > stemmed word > phrase bonus > prefix > typo.
_BOOST_EXACT = 10
_BOOST_STEMMED = 3
_BOOST_PHRASE = 2
_BOOST_PREFIX = 1
_BOOST_FUZZY = 0.2

# below this length a fuzzy match is too loose (every 4-letter word is one
# edit away from dozens of others)
_FUZZY_MIN_LENGTH = 5

# shortest prefix indexed in the ngram fields (`min_gram` of the
# `autocomplete_filter`, see the analysis settings in search/mapping.py)
_NGRAM_MIN_LENGTH = 2

# "GR20", "D10", "K2": letters and the digits glued to them
_LETTERS_DIGITS_RE = re.compile(r'([^\W\d]+)(\d+)')


def _title_fields(suffix, search_lang):
    """Return the `title_<lang>.<suffix>` field of every language.

    Always search every language, using explicit field names rather than a
    `title_*` wildcard so the query does not depend on ES resolving the
    field pattern correctly. Documents only translated in a language other
    than the preferred one (e.g. waypoints) must still be found. The
    preferred language (if given) is boosted so its matches rank first
    without excluding the other languages.
    """
    return [
        f'title_{lang}.{suffix}' + ('^3' if search_lang and lang == search_lang else '')
        for lang in default_langs
    ]


def _prefix_query(word, search_lang, **options):
    """Return the query of a word that may be incomplete."""
    glued = _LETTERS_DIGITS_RE.fullmatch(word)
    if not glued:
        return MultiMatch(
            query=word,
            fields=_title_fields('ngram', search_lang),
            type='best_fields',
            # "Albert1er" is one word, but the analyzer splits it: all its
            # parts must match
            operator='and',
            zero_terms_query='none',
            **options,
        )
    # the analyzers split "GR20" in "gr" and "20". In the ngram fields "gr" is
    # also the beginning of "Grenoble", and the "d" of "D10" is not there at all
    # (no single character): the letters must be a whole word, only the number
    # may be incomplete. A single digit is not in the ngram fields either: "GR2"
    # is "GR" until the next digit is typed, but "K2" is the whole word "K2".
    letters, digits = glued.groups()
    must = [_whole_word_query(letters, search_lang)]
    if len(digits) >= _NGRAM_MIN_LENGTH:
        must.append(
            MultiMatch(
                query=digits,
                fields=_title_fields('ngram', search_lang),
                type='best_fields',
                operator='and',
                zero_terms_query='none',
            )
        )
    elif len(letters) < _NGRAM_MIN_LENGTH:
        must.append(_whole_word_query(digits, search_lang))
    return Bool(must=must, **options)


def _whole_word_query(text, search_lang):
    return MultiMatch(
        query=text,
        fields=_title_fields('raw', search_lang),
        type='best_fields',
        zero_terms_query='none',
    )


# sort of a full-text search: relevance first, then the id to break the ties
# between documents with the same score, so that paging is stable
SCORE_SORT = ({'_score': {'order': 'desc'}}, {'id': {'order': 'desc'}})


def search_preference(search_term):
    """Return the ES `preference` that sends a search to the same shard copies."""
    # ES computes the scores per shard copy, and the primary and the replica of
    # a shard can give the same document a slightly different score (their
    # deleted documents differ). Without a preference, the pages of a search
    # can hit different copies, see different orders and skip or repeat
    # documents. One preference per search term keeps all the pages of a
    # search on the same copies and still spreads the searches over the
    # cluster. Hashed: a preference must not start with `_`.
    return hashlib.sha1(search_term.encode(), usedforsecurity=False).hexdigest()


def _strict_title_query(search_term, search_lang=None):
    """Build the strict text query used on the titles of the documents.

    The same query is used whatever the number of words (it used to be a
    typo-tolerant prefix query for one word and a stemmed exact query for
    several, which gave contradictory results: "Vens" ranked far behind
    unrelated titles, but "le Vens" found it first). It is a disjunction of
    clauses of decreasing strictness, so the better the match, the higher
    the score:

    - `raw`: all the words, as written (only case and accents ignored).
      Without this clause a whole word could not be told apart from the
      beginning of a longer one, since the `ngram` fields index prefixes.
    - `contentheavy`: all the words, in any order, stemmed and without stop
      words ("Arêtes de Gerbier" matches "Gerbier : Traversée des arêtes"),
      plus a bonus when they also appear close to each other.
    - `ngram`: the last word may be incomplete (as-you-type), the other
      ones must be complete words.
    - a typo-tolerant match on the `ngram` fields, for long single words
      only. It is not applied to several words: once stemmed, distinct
      short words can be one edit apart and unrelated titles would match.
    """
    words = _WORD_RE.findall(search_term)
    stemmed_fields = _title_fields('contentheavy', search_lang)
    ngram_fields = _title_fields('ngram', search_lang)

    should = [
        MultiMatch(
            query=search_term,
            fields=_title_fields('raw', search_lang),
            type='best_fields',
            operator='and',
            zero_terms_query='none',
            boost=_BOOST_EXACT,
        ),
        MultiMatch(
            query=search_term,
            fields=stemmed_fields,
            type='best_fields',
            operator='and',
            zero_terms_query='none',
            boost=_BOOST_STEMMED,
        ),
    ]

    if len(words) > 1:
        should.append(
            MultiMatch(
                query=search_term,
                fields=stemmed_fields,
                type='phrase',
                slop=4,
                zero_terms_query='none',
                boost=_BOOST_PHRASE,
            )
        )
        # the words but the last one must be complete. A word that is a stop
        # word in some language is ignored there (zero_terms_query='all'),
        # so "le vens" behaves like "vens".
        #
        # The ngram fields start at 2 letters: a last word of one letter
        # ("mont b") cannot match anything there and would empty the result,
        # so it is left out until the user types the next letter.
        has_prefix = len(words[-1]) >= _NGRAM_MIN_LENGTH
        must = [
            MultiMatch(
                query=' '.join(words[:-1]),
                fields=stemmed_fields,
                type='best_fields',
                operator='and',
                zero_terms_query='all' if has_prefix else 'none',
            )
        ]
        if has_prefix:
            must.append(_prefix_query(words[-1], search_lang))
        should.append(Bool(must=must, boost=_BOOST_PREFIX))
    else:
        # the word, not the term: "(GR2)" ends with a parenthesis, not a digit
        word = words[0] if words else search_term
        should.append(_prefix_query(word, search_lang, boost=_BOOST_PREFIX))
        if len(words[0] if words else '') >= _FUZZY_MIN_LENGTH:
            should.append(
                MultiMatch(
                    query=search_term,
                    fields=ngram_fields,
                    type='best_fields',
                    operator='and',
                    fuzziness=1,
                    # the first letter is assumed to be right: far fewer
                    # candidate terms, and typos rarely hit the first letter
                    prefix_length=1,
                    # max_expansions caps how many candidate terms the fuzzy
                    # match can consider, not the edit distance. With a low
                    # value the exact term the user typed can lose out to
                    # unrelated ones on an index as large as ours. 50 is
                    # elasticsearch's own default for fuzzy queries.
                    max_expansions=50,
                    zero_terms_query='none',
                    boost=_BOOST_FUZZY,
                )
            )

    return Bool(should=should, minimum_should_match=1)


# Levels of the text search. The strict one is the rule (users complained of
# too many loose results); the relaxed ones are only tried when the strict one
# finds nothing good, see `relax_level`.
LEVEL_STRICT = 0
# the generic words ("Mont", "Pic", "Refuge"...) are optional
LEVEL_RELAXED = 1
# and the other words of 5+ letters tolerate a typo
LEVEL_TYPO = 2

# What the document is about, beyond its title (see search/context.py), is searched
# when the strict search of several words finds fewer than `_RELAX_BELOW_TOTAL`
# documents, whatever the level above: a flag of the level, not a level. Only the
# types that have context fields.
LEVEL_CONTEXT = 4
CONTEXT_TYPES = (WAYPOINT_TYPE, ROUTE_TYPE, OUTING_TYPE, BOOK_TYPE, MAP_TYPE)

# the strict hits stay first in a relaxed result: their clauses are kept in the
# relaxed query with a boost no relaxed score can reach
_BOOST_STRICT_KEPT = 1000
# the generic words matched next to the core ones: a small bonus
_BOOST_GENERIC = 0.5
# the documents found by their context only: after all the others, the weights of
# the quality and the popularity order them
_BOOST_CONTEXT = 0.01
# the text of the articles (summary and description), after their title
_BOOST_CONTENT = 0.02

# the strict search finds "nothing good" below this number of results...
_RELAX_BELOW_TOTAL = 5
# ... when none of them has the words close to each other (slop of the phrase)
_CLOSE_SLOP = 2

CLOSE_AGGREGATION = 'close'
# the documents found by their context, among all the documents of the type: the
# strict search found none of them, whose titles miss some words
CONTEXT_AGGREGATION = 'context'


def _split_words(search_term):
    """Return the words of a term, split into (core words, generic words)."""
    words = _WORD_RE.findall(search_term)
    return (
        [word for word in words if not is_generic(word)],
        [word for word in words if is_generic(word)],
    )


def relax_level(search_term, total, close, found_by_context=0):
    """Decide how far a text search of several words is relaxed.

    The one place of the decision, for the search box, the listings and the
    maps. `total` is the number of documents of the strict search (of one
    document type) and `close` how many of them have the words close to each
    other (the `close` aggregation, which counts all the hits, not the page
    returned: the decision is the same on every page). `found_by_context` is the
    number of documents having all the words in their title or their context
    (the `context` aggregation, see `context_count_needed`).

    Returns LEVEL_STRICT when the strict search is kept, which is also the case
    when the relaxed one would find the same documents.
    """
    if len(_WORD_RE.findall(search_term)) < 2:
        return LEVEL_STRICT
    core, generic = _split_words(search_term)
    # nothing tells the documents apart: all of them would match
    if not core:
        return LEVEL_STRICT
    can_relax = bool(generic)
    can_tolerate_typos = any(len(word) >= _FUZZY_MIN_LENGTH for word in core)
    if total == 0:
        # a typo is a guess, worse than the words all found, in the context of
        # the documents: "traversée corse" found "Col de la Corne" before the
        # traverses of Corsica
        if can_tolerate_typos and not found_by_context:
            return LEVEL_TYPO
        return LEVEL_RELAXED if can_relax else LEVEL_STRICT
    if total < _RELAX_BELOW_TOTAL and close == 0 and can_relax:
        return LEVEL_RELAXED
    return LEVEL_STRICT


def relaxation_possible(search_term):
    """Tell whether a text search could be relaxed (else no need to measure)."""
    return relax_level(search_term, 0, 0) != LEVEL_STRICT


def close_filter(search_term):
    """Return the filter counting the documents having the words close together."""
    return MultiMatch(
        query=search_term,
        fields=_title_fields('contentheavy', None),
        # the last word may be incomplete, like in the strict query: "Mont Bla"
        # is on its way to "Mont Blanc", whose words are close
        type='phrase_prefix',
        slop=_CLOSE_SLOP,
        zero_terms_query='none',
    )


def context_possible(search_term, doc_type):
    """Tell whether the context of the documents could be searched (see context.py).

    Not for one word: every keystroke of the search box would search twice.
    """
    return doc_type in CONTEXT_TYPES and len(_WORD_RE.findall(search_term)) >= 2


def context_count_needed(search_term, doc_type):
    """Tell whether the documents found by their context must be counted.

    Only when they decide between the typo level and another one (see
    `relax_level`).
    """
    return relax_level(search_term, 0, 0) == LEVEL_TYPO and context_possible(
        search_term, doc_type
    )


def add_level_aggregations(search, search_term, doc_type):
    """Add to a strict search (not to the others) the counts deciding its level."""
    if relaxation_possible(search_term):
        search.aggs.bucket(
            CLOSE_AGGREGATION, 'filter', filter=close_filter(search_term)
        )
    if context_count_needed(search_term, doc_type):
        # `global`: among all the documents, not the hits of the strict search
        search.aggs.bucket(CONTEXT_AGGREGATION, 'global').bucket(
            'found', 'filter', filter=_context_filter(search_term, None)
        )
    return search


def level_of_response(search_term, doc_type, response):
    """Return the level to search with, from the response of a strict search."""
    total = response.hits.total.value
    level = LEVEL_STRICT
    if relaxation_possible(search_term):
        found_by_context = (
            response.aggregations[CONTEXT_AGGREGATION].found.doc_count
            if context_count_needed(search_term, doc_type)
            else 0
        )
        level = relax_level(
            search_term,
            total,
            response.aggregations[CLOSE_AGGREGATION].doc_count,
            found_by_context,
        )
    # whether or not the few hits are close
    if total < _RELAX_BELOW_TOTAL and context_possible(search_term, doc_type):
        level |= LEVEL_CONTEXT
    return level


def _core_word_query(word, search_lang, prefix, level):
    """Return the query of a core word, which every document must match."""
    # `raw` next to the stemmed fields: a word that is a stop word in some
    # language ("will") is not in them, and must not match every document
    raw_fields = _title_fields('raw', search_lang)
    should = [
        MultiMatch(
            query=word,
            fields=fields,
            type='best_fields',
            operator='and',
            zero_terms_query='none',
        )
        for fields in (_title_fields('contentheavy', search_lang), raw_fields)
    ]
    if prefix and len(word) >= _NGRAM_MIN_LENGTH:
        should.append(_prefix_query(word, search_lang))
    if level >= LEVEL_TYPO and len(word) >= _FUZZY_MIN_LENGTH:
        # whole words (`raw`), not the ngrams: far fewer false positives
        should.append(
            MultiMatch(
                query=word,
                fields=raw_fields,
                type='best_fields',
                operator='and',
                fuzziness=1,
                prefix_length=1,
                max_expansions=50,
                zero_terms_query='none',
                boost=_BOOST_FUZZY,
            )
        )
    return Bool(should=should, minimum_should_match=1)


def _relaxed_title_query(search_term, search_lang, level):
    """Return the query of a relaxed level, or None if it is the strict one.

    The core words (the ones that are not generic) must all match, the last
    word of the term may be incomplete if it is a core word, and the generic
    words only add a small bonus.
    """
    words = _WORD_RE.findall(search_term)
    core, generic = _split_words(search_term)
    if len(words) < 2 or not core:
        return None

    must = [
        _core_word_query(word, search_lang, prefix=index == len(words) - 1, level=level)
        for index, word in enumerate(words)
        if not is_generic(word)
    ]
    should = []
    if generic:
        should.append(
            MultiMatch(
                query=' '.join(generic),
                fields=_title_fields('raw', search_lang),
                type='best_fields',
                zero_terms_query='none',
                boost=_BOOST_GENERIC,
            )
        )
    return Bool(must=must, should=should)


# Weight of a waypoint in a text search, by waypoint type (1 when not listed).
# Many titles share a name ("la Meije" is a summit, a pass, a glacier, a hut,
# a shop...) and match the search term about equally well: the type then
# decides, the most searched ones first. The weights stay close to 1, so a
# better title match still wins: with a summit at 1.5 and a lake at 1.15,
# "Aiguille du Lac Blanc" ranked above the lakes named "Lac Blanc".
WAYPOINT_TYPE_WEIGHTS = {
    'summit': 1.2,
    'hut': 1.12,
    'pass': 1.12,
    'climbing_outdoor': 1.12,
    'access': 1.05,
    'lake': 1.05,
    'shelter': 1.05,
    'bivouac': 1.05,
    'gite': 1.05,
    'locality': 0.9,
    'virtual': 0.9,
    'local_product': 0.8,
    'camp_site': 0.8,
    'weather_station': 0.8,
    'webcam': 0.8,
    'misc': 0.8,
}


def _context_filter(search_term, search_lang):
    """Return the filter of the documents found by their context (see context.py).

    Every word is in the title or the context, and the title has at least one of
    them or the document is of the kind searched (a type, an activity) in the area
    searched: "via ferrata vercors", "meije ski", "refuge vanoise". The areas alone
    never do ("Vercors" would find every document of the range), nor the kind
    alone. Only for the fallback: in the strict query "Mont Blanc" would find the
    whole Mont-Blanc range.

    The articles and the prepositions are left out: "traversée de la corse" is
    "traversée corse", whose documents seldom have a "de" in their title.
    """
    words = _WORD_RE.findall(search_term)
    words = [word for word in words if not is_small_word(word)] or words
    search_term = ' '.join(words)
    stemmed_fields = _title_fields('contentheavy', search_lang)
    # `raw` next to the stemmed fields: a stop word of some language ("col" in
    # Italian) is not in them, and must not match every document
    every_word = [
        Bool(
            should=[
                MultiMatch(
                    query=word,
                    fields=stemmed_fields,
                    operator='and',
                    zero_terms_query='none',
                ),
                MultiMatch(query=word, fields=_title_fields('raw', search_lang)),
                MultiMatch(query=word, fields=['context', 'context_kind']),
            ],
            minimum_should_match=1,
        )
        for word in words
    ]
    about = Bool(
        should=[
            MultiMatch(
                query=search_term,
                fields=stemmed_fields,
                operator='or',
                zero_terms_query='none',
            ),
            Bool(
                must=[
                    MultiMatch(query=search_term, fields=['context_kind']),
                    MultiMatch(query=search_term, fields=['context']),
                ]
            ),
        ],
        minimum_should_match=1,
    )
    return Bool(must=[*every_word, about])


def _context_query(search_term, search_lang):
    """Return the query of the documents found by their context (`_context_filter`)."""
    return ConstantScore(
        filter=_context_filter(search_term, search_lang), boost=_BOOST_CONTEXT
    )


def get_text_query_on_title(search_term, search_lang=None, level=LEVEL_STRICT):
    """Build the text query used on the titles of the documents.

    The strict query (see `_strict_title_query`), or, for a `level` above
    LEVEL_STRICT, the strict one OR the relaxed one (see `relax_level`, which
    decides the level from the response of the strict query), OR the one of the
    context (LEVEL_CONTEXT, see `_context_query`).
    """
    strict = _strict_title_query(search_term, search_lang)
    relaxed = (
        _relaxed_title_query(search_term, search_lang, level & ~LEVEL_CONTEXT)
        if level & ~LEVEL_CONTEXT > LEVEL_STRICT
        else None
    )
    context = (
        _context_query(search_term, search_lang) if level & LEVEL_CONTEXT else None
    )
    if relaxed is None and context is None:
        return strict
    # the strict hits stay first
    should = [
        Bool(should=strict.should, minimum_should_match=1, boost=_BOOST_STRICT_KEPT)
    ]
    should += [query for query in (relaxed, context) if query is not None]
    return Bool(should=should, minimum_should_match=1)


# Weight of a document in a text search by its quality (1 when the document
# has none): among titles that tie, the pages that are filled in come first
# ("Verte" ranked "Montagne verte", an empty page, before "Aiguille Verte").
# The weights of a document multiply each other: they are kept close to 1, so
# that all together they stay under the ratio at which a better title loses
# (1.3, see WAYPOINT_TYPE_WEIGHTS).
QUALITY_WEIGHTS = {
    'empty': 0.96,
    'draft': 0.98,
    'medium': 1,
    'fine': 1.02,
    'great': 1.03,
}

# Weight of an outing in a text search by its age: "Dent de Crolles" listed
# the outings of 2015 and 2008 first. (the oldest bound of the period, in
# ElasticSearch date math rounded to the day so that the filters are cached,
# the newest one or None, weight): the periods do not overlap
OUTING_AGE_WEIGHTS = (
    ('now-1y/d', None, 1.1),
    ('now-3y/d', 'now-1y/d', 1.06),
    ('now-10y/d', 'now-3y/d', 1.03),
)


def _outing_age_function(oldest, newest, weight):
    bounds = {'gte': oldest}
    if newest:
        bounds['lt'] = newest
    return {'filter': Range(date_end=bounds), 'weight': weight}


def get_text_query(search_term, doc_type, search_lang=None, level=LEVEL_STRICT):
    """Build the text query of a document type: the title query, weighted.

    The weights are those of independent families, which multiply each
    other; inside a family a document matches at most one function: the
    quality (all the types), the waypoint type (see WAYPOINT_TYPE_WEIGHTS) and
    the age of the outings (see OUTING_AGE_WEIGHTS). The popularity (the outings
    of the waypoints and the routes) is one more factor. The text of the articles is
    searched too, after their title.
    """
    query = get_text_query_on_title(search_term, search_lang, level)
    if doc_type == ARTICLE_TYPE:
        query = Bool(
            should=[
                query,
                MultiMatch(
                    query=search_term,
                    fields=[f'content_{lang}' for lang in default_langs],
                    type='best_fields',
                    operator='and',
                    zero_terms_query='none',
                    boost=_BOOST_CONTENT,
                ),
            ],
            minimum_should_match=1,
        )
    functions = [
        {'filter': Term(quality=sortable_quality_types[quality]), 'weight': weight}
        for quality, weight in QUALITY_WEIGHTS.items()
    ]
    if doc_type in (WAYPOINT_TYPE, ROUTE_TYPE):
        # computed at the indexing (scripts/es/sync.py); 1 for a document that has
        # none (an index built before it existed)
        functions.append({'field_value_factor': {'field': 'popularity', 'missing': 1}})
    if doc_type == WAYPOINT_TYPE:
        functions += [
            {'filter': Term(waypoint_type=waypoint_type), 'weight': weight}
            for waypoint_type, weight in WAYPOINT_TYPE_WEIGHTS.items()
        ]
    elif doc_type == OUTING_TYPE:
        functions += [_outing_age_function(*period) for period in OUTING_AGE_WEIGHTS]
    return FunctionScore(
        query=query,
        functions=functions,
        # a function that does not match leaves the score as it is
        score_mode='multiply',
        boost_mode='multiply',
    )


search_documents = {
    AREA_TYPE: SearchArea,
    ARTICLE_TYPE: SearchArticle,
    BOOK_TYPE: SearchBook,
    IMAGE_TYPE: SearchImage,
    OUTING_TYPE: SearchOuting,
    XREPORT_TYPE: SearchXreport,
    ROUTE_TYPE: SearchRoute,
    MAP_TYPE: SearchTopoMap,
    USERPROFILE_TYPE: SearchUser,
    WAYPOINT_TYPE: SearchWaypoint,
}
