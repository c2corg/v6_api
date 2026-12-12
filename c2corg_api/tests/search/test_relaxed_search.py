"""Numbers, relaxed searches, and the weights of the text search, end to end."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from elasticsearch_dsl.search import MultiSearch

from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint, WaypointLocale
from c2corg_api.search.advanced_search import search_with_ids
from c2corg_api.tests.search import reset_search_index

POINT = 'SRID=3857;POINT(635956 5723604)'
BBOX = '635000,5723000,637000,5724000'


def _waypoint(title, lang='fr', waypoint_type='summit'):
    return Waypoint(
        waypoint_type=waypoint_type,
        elevation=2000,
        geometry=DocumentGeometry(geom=POINT),
        locales=[WaypointLocale(lang=lang, title=title)],
    )


def _outing(title, day=None, geom=POINT, quality='draft'):
    day = day or datetime(2016, 1, 1, tzinfo=UTC).date()
    return Outing(
        activities=['hiking'],
        quality=quality,
        date_start=day,
        date_end=day,
        locales=[OutingLocale(lang='fr', title=title)],
        geometry=DocumentGeometry(geom=geom),
    )


def _search(client, query, types, limit=10):
    params = urlencode({'q': query, 't': types, 'pl': 'fr', 'limit': limit})
    return client.get(f'/search?{params}', status=200).json


def _ids(result):
    return [doc['document_id'] for doc in result['documents']]


# B: a number is a document id and also a title


@pytest.fixture
def numbers(session):
    """A summit, and another one titled with the id of the first."""
    target = _waypoint('Pointe Cachée')
    session.add(target)
    session.flush()
    titled = _waypoint(str(target.document_id))
    other = _waypoint(f'Pointe {target.document_id}')
    session.add_all([titled, other])
    session.flush()
    reset_search_index(session)
    return target, titled, other


def test_number_finds_the_document_then_the_titles(client, numbers):
    target, titled, other = numbers
    result = _search(client, str(target.document_id), 'w')['waypoints']

    # the document of that id, then the titles, each once
    assert _ids(result)[0] == target.document_id
    assert sorted(_ids(result)) == sorted(
        [target.document_id, titled.document_id, other.document_id]
    )
    assert result['total'] == 3


def test_number_limit_keeps_the_document_of_that_id(client, numbers):
    target, _, _ = numbers
    result = _search(client, str(target.document_id), 'w', limit=1)['waypoints']

    assert _ids(result) == [target.document_id]
    # the total is not the page
    assert result['total'] == 3


def test_number_of_a_document_that_is_also_its_title_is_not_repeated(client, session):
    waypoint = _waypoint('placeholder')
    session.add(waypoint)
    session.flush()
    waypoint.locales[0].title = str(waypoint.document_id)
    session.flush()
    reset_search_index(session)

    result = _search(client, str(waypoint.document_id), 'w')['waypoints']

    assert _ids(result) == [waypoint.document_id]
    assert result['total'] == 1


def test_number_finds_a_document_the_index_does_not_know_yet(client, session):
    reset_search_index(session)
    waypoint = _waypoint('Pointe Fraîche')
    session.add(waypoint)
    session.flush()

    result = _search(client, str(waypoint.document_id), 'w')['waypoints']

    assert _ids(result) == [waypoint.document_id]
    assert result['total'] == 1


def test_number_in_a_type_without_that_document_or_title(client, numbers):
    target, _, _ = numbers
    body = _search(client, str(target.document_id), 'w,r')

    assert body['routes'] == {'documents': [], 'total': 0}


def test_number_title_only(client, session):
    session.add(_waypoint('2050'))
    session.flush()
    reset_search_index(session)

    result = _search(client, '2050', 'w')['waypoints']

    # no document has that id (the ids of the tests are far from 2050 or are
    # not summits titled so): the summit is found by its title
    assert [d['locales'][0]['title'] for d in result['documents']] == ['2050']
    assert result['total'] == 1


# C: the relaxed search is a second request, only for the types that need it


@pytest.fixture
def buet(session):
    """Summits that the strict search finds and others that only the relaxed does."""
    session.add_all(
        [
            _route('Mont Buet'),
            _route('Refuge Albert 1er'),
            _waypoint('Le Buet'),
            _waypoint('Refuge Albert 1er'),
            _waypoint('Lac Albert 1er'),
            _waypoint('Mont Oreb par le col du Buet'),
        ]
    )
    session.flush()
    reset_search_index(session)


def _route(title):
    return Route(
        activities=['mountain_climbing'],
        elevation_max=3000,
        elevation_min=2000,
        locales=[RouteLocale(lang='fr', title=title)],
    )


def _count_multi_searches():
    execute = MultiSearch.execute
    calls = []

    def counting(self, *args, **kwargs):
        calls.append(len(self._searches))
        return execute(self, *args, **kwargs)

    return calls, patch.object(MultiSearch, 'execute', counting)


def test_relaxed_search_is_a_second_request_for_the_types_that_need_it(client, buet):
    calls, patched = _count_multi_searches()
    with patched:
        result = _search(client, 'Mont Buet', 'w,r')

    titles = [d['locales'][0]['title'] for d in result['waypoints']['documents']]
    # the strict hit first
    assert titles == ['Mont Oreb par le col du Buet', 'Le Buet']
    assert result['waypoints']['total'] == 2
    # the strict multi-search of the two types, then the two again: the strict
    # search finds few documents of each (the context is searched when it finds
    # fewer than 5) and the waypoints are relaxed too
    assert calls == [2, 2]


@pytest.fixture
def lakes(session):
    """Five waypoints that the strict search finds, and a route that it does not."""
    session.add_all(
        [_waypoint(f'Lac des Vaches {number}') for number in range(5)]
        + [_route('Lac des Chevres')]
    )
    session.flush()
    reset_search_index(session)


def test_strict_search_is_a_single_request_when_it_finds_enough(client, lakes):
    calls, patched = _count_multi_searches()
    with patched:
        result = _search(client, 'Lac des Vaches', 'w')

    assert result['waypoints']['total'] == 5
    assert calls == [1]


def test_one_word_is_a_single_request(client, buet):
    calls, patched = _count_multi_searches()
    with patched:
        result = _search(client, 'Buet', 'w,r')

    assert result['waypoints']['total'] == 2
    # one multi-search (of the two types), not a second one for the context
    assert calls == [2]


def test_few_strict_hits_are_searched_again_for_their_context(client, buet):
    calls, patched = _count_multi_searches()
    with patched:
        result = _search(client, 'Refuge Albert 1er', 'w,r')

    titles = [d['locales'][0]['title'] for d in result['waypoints']['documents']]
    assert titles[0] == 'Refuge Albert 1er'
    assert 'Lac Albert 1er' not in titles
    assert calls == [2, 2]


# C: a list, its pages and its map show the same documents


@pytest.fixture
def buet_outings(session):
    """Outings of "Le Buet" (one far away), and three that the strict search finds."""
    session.add_all(
        [
            _outing('Le Buet', day=datetime(2016, 1, 1, tzinfo=UTC).date()),
            _outing(
                'Le Buet par le Mont Oreb', day=datetime(2016, 1, 2, tzinfo=UTC).date()
            ),
            _outing(
                'Mont Oreb : tour du Buet', day=datetime(2016, 1, 3, tzinfo=UTC).date()
            ),
            _outing('Le Buet', day=datetime(2016, 1, 4, tzinfo=UTC).date()),
            _outing('Mont Oreb par le col du Buet'),
            _outing('Le Buet', geom='SRID=3857;POINT(0 0)'),
        ]
    )
    session.flush()
    reset_search_index(session)


def _titles(client, query):
    return [
        doc['locales'][0]['title']
        for doc in client.get(f'/outings?{query}', status=200).json['documents']
    ]


def test_list_pages_and_map_show_the_same_documents(client, buet_outings):
    query = urlencode({'q': 'Mont Buet', 'pl': 'fr'})
    everything = client.get(f'/outings?{query}&limit=50', status=200).json
    first = client.get(f'/outings?{query}&limit=2&offset=0', status=200).json
    second = client.get(f'/outings?{query}&limit=2&offset=2', status=200).json
    third = client.get(f'/outings?{query}&limit=2&offset=4', status=200).json

    # the same decision on every page
    assert first['total'] == second['total'] == third['total'] == everything['total']
    paged = [
        d['document_id'] for page in (first, second, third) for d in page['documents']
    ]
    assert paged == [d['document_id'] for d in everything['documents']]
    assert len(set(paged)) == everything['total']
    # the strict hits first, then the relaxed ones
    titles = [d['locales'][0]['title'] for d in everything['documents']]
    assert set(titles[:3]) == {
        'Le Buet par le Mont Oreb',
        'Mont Oreb : tour du Buet',
        'Mont Oreb par le col du Buet',
    }
    assert titles[3:] == ['Le Buet'] * 3
    assert everything['total'] == 6

    heatmap = client.get(f'/outings/map/heatmap?bbox={BBOX}&{query}', status=200).json[
        'buckets'
    ]
    # all the documents of the list, but the one of (0, 0), outside the box
    assert sum(bucket['count'] for bucket in heatmap) == everything['total'] - 1


def test_list_without_relaxation_is_unchanged(client, buet_outings):
    # one word: never relaxed
    assert set(_titles(client, 'q=Buet&pl=fr')) >= {'Le Buet'}
    assert 'Mont Oreb : tour du Buet' in _titles(client, 'q=Buet&pl=fr')


def test_list_is_not_relaxed_because_of_a_filter(client, session):
    # "Mont Blanc" exists: the filter excludes it, and "Lac Blanc" is not asked
    session.add_all(
        [_waypoint('Mont Blanc'), _waypoint('Lac Blanc', waypoint_type='lake')]
    )
    session.flush()
    reset_search_index(session)

    found = client.get('/waypoints?q=Mont+Blanc&wtyp=lake', status=200).json

    assert found['total'] == 0


# search_with_ids used to drop the text query of a waypoint search


def test_search_with_ids_keeps_the_text_query(client, session):
    documents = [_waypoint('Aiguille Verte'), _waypoint('Pointe Noire')]
    session.add_all(documents)
    session.flush()
    reset_search_index(session)
    ids = [doc.document_id for doc in documents]

    found, total = search_with_ids(
        {'q': 'Verte'}, {'limit': 10, 'offset': 0, 'lang': 'fr'}, WAYPOINT_TYPE, ids
    )

    assert found == [ids[0]]
    assert total == 1


def test_search_with_ids_relaxes_like_a_list(client, session):
    documents = [_waypoint('Le Buet'), _waypoint('Le Cervin')]
    session.add_all(documents)
    session.flush()
    reset_search_index(session)
    ids = [doc.document_id for doc in documents]

    found, total = search_with_ids(
        {'q': 'Mont Buet'}, {'limit': 10, 'offset': 0, 'lang': 'fr'}, WAYPOINT_TYPE, ids
    )

    assert found == [ids[0]]
    assert total == 1


# D: the age of the outings in the ranking


def test_recent_outings_come_first_among_the_same_titles(client, session):
    today = datetime.now(UTC).date()
    # the newest first: the ids break the ties the other way round
    ages = [timedelta(days=60), timedelta(days=2 * 365), timedelta(days=5 * 365)]
    outings = [_outing('Dent de Crolles', day=today - age) for age in ages]
    outings.append(_outing('Dent de Crolles', day=today - timedelta(days=15 * 365)))
    session.add_all(outings)
    session.flush()
    reset_search_index(session)

    result = _search(client, 'Dent de Crolles', 'o')['outings']

    assert _ids(result) == [outing.document_id for outing in outings]


def test_exact_title_of_an_old_outing_beats_a_recent_longer_one(client, session):
    today = datetime.now(UTC).date()
    old = _outing('Lac Blanc', day=today - timedelta(days=15 * 365), quality='empty')
    recent = _outing('Aiguille du Lac Blanc par le refuge', day=today, quality='great')
    session.add_all([old, recent])
    session.flush()
    reset_search_index(session)

    result = _search(client, 'Lac Blanc', 'o')['outings']

    assert _ids(result) == [old.document_id, recent.document_id]


def test_exact_title_of_an_empty_page_beats_a_great_longer_one(client, session):
    lake = _waypoint('Lac Blanc', waypoint_type='lake')
    lake.quality = 'empty'
    summit = _waypoint('Aiguille du Lac Blanc')
    summit.quality = 'great'
    session.add_all([lake, summit])
    session.flush()
    reset_search_index(session)

    result = _search(client, 'Lac Blanc', 'w')['waypoints']

    assert _ids(result) == [lake.document_id, summit.document_id]
