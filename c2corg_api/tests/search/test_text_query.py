import json
from types import SimpleNamespace

import pytest
from elasticsearch.dsl import Search
from elasticsearch.dsl.response import Response

from c2corg_api.models.area import AREA_TYPE
from c2corg_api.models.article import ARTICLE_TYPE
from c2corg_api.models.book import BOOK_TYPE
from c2corg_api.models.image import IMAGE_TYPE
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.topo_map import MAP_TYPE
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE
from c2corg_api.models.xreport import XREPORT_TYPE
from c2corg_api.search import (
    CLOSE_AGGREGATION,
    CONTEXT_AGGREGATION,
    LEVEL_CONTEXT,
    LEVEL_RELAXED,
    LEVEL_STRICT,
    LEVEL_TYPO,
    add_level_aggregations,
    close_filter,
    context_count_needed,
    context_possible,
    get_text_query,
    get_text_query_on_title,
    level_of_response,
    relax_level,
)
from c2corg_api.search.generic_words import is_generic


def _clauses(term, lang=None):
    return get_text_query_on_title(term, lang).to_dict()['bool']['should']


def _fields_of(clause):
    body = clause['multi_match'] if 'multi_match' in clause else None
    return body['fields'] if body else None


def test_single_word_has_exact_prefix_clauses_and_no_fuzzy_when_short():
    clauses = _clauses('vens')
    suffixes = {c['multi_match']['fields'][0].rsplit('.', 1)[1] for c in clauses}
    assert suffixes == {'raw', 'contentheavy', 'ngram'}
    assert not any('fuzziness' in c['multi_match'] for c in clauses)


def test_exact_clause_outweighs_the_others():
    clauses = _clauses('vens')
    boosts = {
        c['multi_match']['fields'][0].rsplit('.', 1)[1]: c['multi_match']['boost']
        for c in clauses
    }
    assert boosts['raw'] > boosts['contentheavy'] > boosts['ngram']


def test_long_single_word_adds_a_low_weight_fuzzy_clause():
    clauses = _clauses('Venoise')
    fuzzy = [c['multi_match'] for c in clauses if 'fuzziness' in c['multi_match']]
    assert len(fuzzy) == 1
    assert fuzzy[0]['prefix_length'] == 1
    assert fuzzy[0]['boost'] < 1


def test_multi_word_has_no_fuzzy_clause():
    for clause in _clauses('Arêtes de Gerbier'):
        body = clause.get('multi_match') or {}
        assert 'fuzziness' not in body


def test_multi_word_only_the_last_word_is_a_prefix():
    clauses = _clauses('creux no')
    prefix = next(c['bool'] for c in clauses if 'bool' in c)
    head, last = prefix['must']
    assert head['multi_match']['query'] == 'creux'
    assert last['multi_match']['query'] == 'no'
    assert all('.ngram' in f for f in last['multi_match']['fields'])


def test_hyphen_separates_words():
    # "Mont-Blanc" must not be handled as one single (fuzzy) word
    assert any('bool' in c for c in _clauses('Mont-Blanc'))


def test_preferred_language_is_boosted_but_all_languages_are_searched():
    fields = _clauses('vens', 'fr')[0]['multi_match']['fields']
    assert 'title_fr.raw^3' in fields
    assert 'title_en.raw' in fields


def test_one_letter_last_word_is_left_out_of_the_prefix_clause():
    # the ngram fields start at two letters: "b" would match nothing
    clauses = _clauses('mont b')
    prefix = next(c['bool'] for c in clauses if 'bool' in c)
    assert len(prefix['must']) == 1
    assert prefix['must'][0]['multi_match']['query'] == 'mont'


def test_ngram_clauses_need_all_the_tokens_of_a_word():
    # "GR20" is one word for the analyzer of the title fields, which splits it
    # in "gr" and "20": a match of one of them is not a match of the word
    for term in ('GR20', 'Venoise', 'mont Albert1er'):
        for clause in _clauses(term):
            for body in _bodies(clause):
                if '.ngram' in body['fields'][0]:
                    assert body['operator'] == 'and', term


@pytest.mark.parametrize(
    ('term', 'query', 'field'),
    [
        ('GR2', 'GR', 'raw'),
        ('(GR2)', 'GR', 'raw'),
        ('Tour GR2', 'GR', 'raw'),
        ('GR20', '20', 'ngram'),
        ('D10', '10', 'ngram'),
        ('K2', '2', 'raw'),
    ],
)
def test_last_word_ending_with_one_digit(term, query, field):
    # the ngram fields have no single character: "2" would match nothing
    clause = _clauses(term)[-1]
    body = clause['multi_match'] if 'multi_match' in clause else _bodies(clause)[-1]
    assert body['query'] == query
    assert body['fields'][0].endswith(f'.{field}')


def _bodies(clause):
    if 'multi_match' in clause:
        return [clause['multi_match']]
    if 'bool' in clause:
        return [b for c in clause['bool']['must'] for b in _bodies(c)]
    return []


@pytest.mark.parametrize(
    ('term', 'total', 'close', 'level'),
    [
        # nothing close and almost nothing found: the generic words are optional
        ('Mont Buet', 1, 0, LEVEL_RELAXED),
        ('Mont Buet', 4, 0, LEVEL_RELAXED),
        # a good hit (words close to each other), or enough hits: strict
        ('Refuge Albert 1er', 1, 1, LEVEL_STRICT),
        ('Pointe Percée', 3, 2, LEVEL_STRICT),
        ('Mont Buet', 5, 0, LEVEL_STRICT),
        ('Mont Buet', 30, 0, LEVEL_STRICT),
        # nothing at all: the long words tolerate a typo
        ('Mont Cervin', 0, 0, LEVEL_TYPO),
        ('grand veimont', 0, 0, LEVEL_TYPO),
        # no word of 5 letters: only the generic words can be relaxed
        ('Pic Olan', 0, 0, LEVEL_RELAXED),
        ('Mont Buet', 0, 0, LEVEL_RELAXED),
        # one word: never relaxed
        ('Buet', 0, 0, LEVEL_STRICT),
        ('GR20', 0, 0, LEVEL_STRICT),
        # nothing but generic words: nothing tells the documents apart
        ('Refuge du Col', 0, 0, LEVEL_STRICT),
        # no generic word and no long word: the relaxed query is the strict one
        ('Tour Eiffel', 2, 0, LEVEL_STRICT),
        ('le Vens', 2, 0, LEVEL_RELAXED),
    ],
)
def test_relax_level(term, total, close, level):
    assert relax_level(term, total, close) == level


@pytest.mark.parametrize(
    ('term', 'level'),
    [
        # all the words are found in the context of some documents: no guess
        ('traversée corse', LEVEL_STRICT),
        ('traversée de la corse', LEVEL_RELAXED),
    ],
)
def test_no_typo_level_when_the_context_finds_the_words(term, level):
    assert relax_level(term, 0, 0) == LEVEL_TYPO
    assert relax_level(term, 0, 0, found_by_context=3) == level


def test_adjectives_are_not_generic():
    for word in ('grand', 'petit', 'blanc', 'Verte', 'Noire'):
        assert not is_generic(word)
    # lowercase and accents are ignored
    for word in ('Mont', 'TÊTE', 'Brèche', 'Aiguilles', "d'", 'Cabane'):
        assert is_generic(word.split("'")[0])


def _relaxed(term, level):
    return get_text_query_on_title(term, None, level).to_dict()['bool']


def test_strict_level_is_the_strict_query():
    assert get_text_query_on_title('Mont Buet', None, LEVEL_STRICT).to_dict() == (
        get_text_query_on_title('Mont Buet').to_dict()
    )


def test_relaxed_query_keeps_the_strict_one_first():
    strict, relaxed = _relaxed('Mont Buet', LEVEL_RELAXED)['should']
    assert strict['bool']['should'] == _clauses('Mont Buet')
    assert strict['bool']['boost'] >= 100
    assert 'boost' not in relaxed['bool']


def test_relaxed_query_needs_every_core_word_and_not_the_generic_ones():
    _, relaxed = _relaxed('cabane Albert 1er', LEVEL_RELAXED)['should']
    must = relaxed['bool']['must']
    assert len(must) == 2
    queries = {c['multi_match']['query'] for c in must[0]['bool']['should']}
    assert queries == {'Albert'}
    # the generic word is a bonus, not a condition
    (bonus,) = relaxed['bool']['should']
    assert bonus['multi_match']['query'] == 'cabane'
    assert bonus['multi_match']['boost'] < 1


def test_relaxed_query_last_core_word_may_be_incomplete():
    _, relaxed = _relaxed('Mont Bue', LEVEL_RELAXED)['should']
    (last,) = relaxed['bool']['must']
    suffixes = {
        c['multi_match']['fields'][0].rsplit('.', 1)[1] for c in last['bool']['should']
    }
    assert suffixes == {'contentheavy', 'raw', 'ngram'}


def test_relaxed_query_never_matches_everything():
    # "will" is a stop word in English: its clause has no term left there
    assert "'all'" not in str(_relaxed('will mont', LEVEL_RELAXED)['should'][1])


def test_relaxed_query_has_no_typo_tolerance_before_the_typo_level():
    assert 'fuzziness' not in str(_relaxed('grand veimont', LEVEL_RELAXED))


def test_typo_level_tolerates_a_typo_in_words_of_5_letters_or_more():
    _, relaxed = _relaxed('grand veimont', LEVEL_TYPO)['should']
    fuzzy = {}
    for clause in relaxed['bool']['must']:
        for body in clause['bool']['should']:
            if 'fuzziness' in body['multi_match']:
                fuzzy[body['multi_match']['query']] = body['multi_match']
    assert set(fuzzy) == {'grand', 'veimont'}
    for body in fuzzy.values():
        assert body['fuzziness'] == 1
        assert body['prefix_length'] == 1
        # whole words, not the ngram fields
        assert all('.raw' in field for field in body['fields'])
    # a word of 4 letters is not tolerant
    _, relaxed = _relaxed('Pic Olan', LEVEL_TYPO)['should']
    assert 'fuzziness' not in str(relaxed)


def _functions(doc_type):
    query = get_text_query('Verte', doc_type).to_dict()['function_score']
    assert query['score_mode'] == 'multiply'
    assert query['boost_mode'] == 'multiply'
    return query['functions']


def _weights(functions, field):
    return {
        next(iter(f['filter']['term'].values())): f['weight']
        for f in functions
        if 'term' in f.get('filter', {}) and field in f['filter']['term']
    }


def test_quality_weights_all_types():
    for doc_type in (WAYPOINT_TYPE, ROUTE_TYPE, OUTING_TYPE):
        # empty, draft, medium, fine, great
        assert _weights(_functions(doc_type), 'quality') == {
            0: 0.96,
            1: 0.98,
            2: 1,
            3: 1.02,
            4: 1.03,
        }


def test_waypoint_type_weights_are_kept_for_waypoints_only():
    assert _weights(_functions(WAYPOINT_TYPE), 'waypoint_type')['summit'] == 1.2
    assert not _weights(_functions(ROUTE_TYPE), 'waypoint_type')


def test_outing_age_weights():
    functions = [f for f in _functions(OUTING_TYPE) if 'range' in f.get('filter', {})]
    assert [f['weight'] for f in functions] == [1.1, 1.06, 1.03]
    bounds = [f['filter']['range']['date_end'] for f in functions]
    # rounded to the day, so that the filters can be cached
    assert bounds == [
        {'gte': 'now-1y/d'},
        {'gte': 'now-3y/d', 'lt': 'now-1y/d'},
        {'gte': 'now-10y/d', 'lt': 'now-3y/d'},
    ]
    assert not [f for f in _functions(ROUTE_TYPE) if 'range' in f.get('filter', {})]


def test_close_filter_lets_the_last_word_be_incomplete():
    # "Mont Bla" must count "Mont Blanc" as a close hit, else it would be
    # relaxed while the user is still typing
    body = close_filter('Mont Bla').to_dict()['multi_match']
    assert body['type'] == 'phrase_prefix'
    assert body['slop'] == 2
    assert all('.contentheavy' in field for field in body['fields'])


def _response(total, close=0, found_by_context=0):
    return SimpleNamespace(
        hits=SimpleNamespace(total=SimpleNamespace(value=total)),
        aggregations={
            CLOSE_AGGREGATION: SimpleNamespace(doc_count=close),
            CONTEXT_AGGREGATION: SimpleNamespace(
                found=SimpleNamespace(doc_count=found_by_context)
            ),
        },
    )


@pytest.mark.parametrize(
    ('term', 'total', 'close', 'level'),
    [
        # few strict hits: the context too, also when they are close
        ('meije ski', 0, 0, LEVEL_TYPO | LEVEL_CONTEXT),
        ('via ferrata vercors', 4, 0, LEVEL_CONTEXT),
        ('meije ski', 5, 0, LEVEL_STRICT),
        # not for one word: every keystroke would search twice
        ('Vercors', 0, 0, LEVEL_STRICT),
        ('Vercors', 4, 0, LEVEL_STRICT),
        ('Mont Blanc', 4, 4, LEVEL_CONTEXT),
        ('Mont Blanc', 5, 0, LEVEL_STRICT),
        # on top of the relaxed levels
        ('Mont Buet', 2, 0, LEVEL_RELAXED | LEVEL_CONTEXT),
        ('Pierra Mentha', 0, 0, LEVEL_TYPO | LEVEL_CONTEXT),
    ],
)
def test_level_of_response_adds_the_context(term, total, close, level):
    assert level_of_response(term, WAYPOINT_TYPE, _response(total, close)) == level


def test_context_count_only_decides_between_the_typo_level_and_another():
    assert context_count_needed('traversée corse', ROUTE_TYPE)
    # no word of 5 letters: no typo level
    assert not context_count_needed('Pic Olan', ROUTE_TYPE)
    # one word: no context
    assert not context_count_needed('traversée', ROUTE_TYPE)
    assert not context_count_needed('traversée corse', ARTICLE_TYPE)


def test_the_context_is_counted_among_all_the_documents():
    aggs = add_level_aggregations(Search(), 'traversée corse', ROUTE_TYPE).to_dict()[
        'aggs'
    ]
    # not among the hits of the strict search, which has none of them
    found = aggs[CONTEXT_AGGREGATION]
    assert found['global'] == {}
    assert 'context_kind' in json.dumps(found['aggs']['found']['filter'])

    aggs = add_level_aggregations(Search(), 'Pic Olan', ROUTE_TYPE).to_dict()['aggs']
    assert CONTEXT_AGGREGATION not in aggs


def test_level_of_response_reads_the_context_count():
    search = add_level_aggregations(Search(), 'traversée corse', ROUTE_TYPE)

    def response(found_by_context):
        return Response(
            search,
            {
                'hits': {'total': {'value': 0}, 'hits': []},
                'aggregations': {
                    CLOSE_AGGREGATION: {'doc_count': 0},
                    CONTEXT_AGGREGATION: {
                        'doc_count': 1000,
                        'found': {'doc_count': found_by_context},
                    },
                },
            },
        )

    level = level_of_response('traversée corse', ROUTE_TYPE, response(12))
    assert level == LEVEL_CONTEXT
    level = level_of_response('traversée corse', ROUTE_TYPE, response(0))
    assert level == LEVEL_TYPO | LEVEL_CONTEXT


@pytest.mark.parametrize(
    'doc_type',
    [ARTICLE_TYPE, AREA_TYPE, IMAGE_TYPE, USERPROFILE_TYPE, XREPORT_TYPE],
)
def test_the_types_without_context_do_not_search_it(doc_type):
    assert not context_possible('meije ski', doc_type)
    assert level_of_response('Mont Blanc', doc_type, _response(1, 1)) == LEVEL_STRICT


@pytest.mark.parametrize(
    'doc_type', [WAYPOINT_TYPE, ROUTE_TYPE, OUTING_TYPE, BOOK_TYPE, MAP_TYPE]
)
def test_the_types_with_context_search_it(doc_type):
    assert context_possible('meije ski', doc_type)
    assert not context_possible('meije', doc_type)


def _query(term, level):
    return json.dumps(get_text_query_on_title(term, 'fr', level).to_dict())


def test_context_is_never_in_the_strict_query():
    assert 'context' not in _query('meije ski', LEVEL_STRICT)
    assert 'context' not in _query('meije ski', LEVEL_RELAXED)
    assert 'context' not in json.dumps(
        get_text_query('meije ski', ROUTE_TYPE).to_dict()
    )


def test_context_query_comes_after_the_strict_and_relaxed_hits():
    query = get_text_query_on_title('Mont Buet', 'fr', LEVEL_RELAXED | LEVEL_CONTEXT)
    strict, relaxed, context = query.to_dict()['bool']['should']

    assert strict['bool']['boost'] == 1000
    assert 'context' in json.dumps(context)
    assert 'context' not in json.dumps(relaxed)
    # a constant that no score of the other clauses is as low as
    assert context['constant_score']['boost'] < 0.1


def test_context_query_needs_every_word_and_a_title_or_a_kind_and_an_area():
    query = get_text_query_on_title('via ferrata vercors', 'fr', LEVEL_CONTEXT)
    strict, context = query.to_dict()['bool']['should']
    must = context['constant_score']['filter']['bool']['must']

    # the three words, then the title-or-kind-and-area condition
    assert len(must) == 4
    about = must[-1]['bool']
    assert about['minimum_should_match'] == 1
    title, kind_and_area = about['should']
    assert all('.contentheavy' in field for field in title['multi_match']['fields'])
    fields = [
        clause['multi_match']['fields'] for clause in kind_and_area['bool']['must']
    ]
    assert fields == [['context_kind'], ['context']]


def test_context_query_leaves_out_the_articles_and_the_prepositions():
    query = get_text_query_on_title('traversée de la corse', 'fr', LEVEL_CONTEXT)
    strict, context = query.to_dict()['bool']['should']
    must = context['constant_score']['filter']['bool']['must']

    # "traversée" and "corse", then the title-or-kind-and-area condition
    assert len(must) == 3
    assert must[-1]['bool']['should'][0]['multi_match']['query'] == 'traversée corse'


def test_articles_search_their_text_after_their_title():
    query = get_text_query('nivologie', ARTICLE_TYPE).to_dict()['function_score'][
        'query'
    ]
    title, content = query['bool']['should']

    assert 'title_fr.raw' in json.dumps(title)
    assert content['multi_match']['fields'] == [
        f'content_{lang}'
        for lang in ('fr', 'it', 'de', 'en', 'es', 'ca', 'eu', 'sl', 'zh')
    ]
    assert content['multi_match']['boost'] < 0.1
    # only the articles
    assert 'content_' not in json.dumps(
        get_text_query('nivologie', ROUTE_TYPE).to_dict()
    )


def test_popularity_is_a_factor_of_the_waypoints_and_the_routes():
    for doc_type in (WAYPOINT_TYPE, ROUTE_TYPE):
        functions = _functions(doc_type)
        assert {
            'field_value_factor': {'field': 'popularity', 'missing': 1}
        } in functions
    assert 'popularity' not in json.dumps(_functions(OUTING_TYPE))
