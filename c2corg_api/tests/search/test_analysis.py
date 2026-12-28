import json
from unittest.mock import MagicMock

import pytest
from elasticsearch import ApiError, NotFoundError

from c2corg_api.scripts.initializees import ES_MAPPINGS_DIR
from c2corg_api.search import elasticsearch_config, index_name, synonyms
from c2corg_api.search.mapping import analysis_settings
from c2corg_api.search.synonyms import SYNONYM_SETS, put_synonym_sets


def test_settings_file_is_the_analysis_settings():
    """The file is what the indices get, `analysis_settings` documents it."""
    path = ES_MAPPINGS_DIR / 'settings.json'
    assert json.loads(path.read_text(encoding='utf-8'))['analysis'] == analysis_settings


def test_synonym_sets_are_those_of_the_analyzers():
    filters = analysis_settings['filter'].values()
    names = {f['synonyms_set'] for f in filters if 'synonyms_set' in f}
    assert names == set(SYNONYM_SETS)


def _tokens(analyzer, text):
    client = elasticsearch_config['client']
    response = client.indices.analyze(
        index=index_name('w'), analyzer=analyzer, text=text
    )
    return {token['token'] for token in response['tokens']}


@pytest.mark.usefixtures('session')
@pytest.mark.parametrize(
    'analyzer, text, expected, absent',
    [
        # the abbreviations, both ways, whatever the field
        ('search_raw', 'st jean', {'st', 'saint', 'jean'}, set()),
        ('search_raw', 'saint jean', {'st', 'saint', 'jean'}, set()),
        # not the ngram one: "saint" would be a prefix of "st" ("Stelvio")
        ('search_ngram', 'ste', {'ste'}, {'sainte'}),
        ('search_ngram', 'Aig du Midi', {'aig', 'midi'}, {'aiguille', 'ag'}),
        ('french_heavy_search', 'st jean', {'st', 'saint', 'jean'}, set()),
        # stemmed after the expansion, like the titles
        ('french_heavy_search', 'pte percée', {'pte', 'point', 'perc'}, {'pointe'}),
        ('german_heavy_search', 'mt blanc', {'mt', 'mont', 'blanc'}, set()),
        # the orientations, raw only
        ('search_raw', 'face nord', {'face', 'nord', 'north', 'n'}, set()),
        ('search_raw', 'NW', {'nw', 'no', 'nord', 'ouest', 'northwest'}, set()),
        ('search_raw', 'est', {'e', 'est', 'east'}, set()),
        # one way: a letter or a word of another language is not expanded
        ('search_raw', 'o', {'o'}, {'ouest', 'west'}),
        ('search_raw', 'no', {'no'}, {'nord', 'nw'}),
        ('search_raw', 'se', {'se', 'sud', 'southeast'}, set()),
        ('search_ngram', 'est', {'est'}, {'east', 'e'}),
        ('french_heavy_search', 'face nord', {'face', 'nord'}, {'north', 'n'}),
        # what the splitting of the index did, still done
        ('search_raw', 'Mont-Blanc', {'mont', 'blanc'}, set()),
        ('search_raw', 'GR20', {'gr', '20'}, {'gr20'}),
        ('search_raw', "l'Estrop", {'l', 'estrop'}, set()),
        ('search_raw', 'MontBlanc', {'mont', 'blanc'}, set()),
    ],
)
def test_search_analyzers(analyzer, text, expected, absent):
    tokens = _tokens(analyzer, text)
    assert expected <= tokens
    assert not absent & tokens


@pytest.mark.usefixtures('session')
def test_the_sets_of_the_cluster_are_those_of_the_code():
    # written when the indices were created
    assert put_synonym_sets(elasticsearch_config['client']) == []


def _stored(rules):
    return {
        'synonyms_set': [
            {'id': f'{number:04d}', 'synonyms': rule}
            for number, rule in enumerate(rules)
        ]
    }


def test_an_unchanged_set_is_not_written():
    client = MagicMock()
    client.synonyms.get_synonym.side_effect = lambda id, size: _stored(SYNONYM_SETS[id])
    assert put_synonym_sets(client) == []
    client.synonyms.put_synonym.assert_not_called()


def test_a_changed_or_missing_set_is_written_in_the_order_of_its_rules():
    client = MagicMock()
    stored = {'c2corg-abbreviations': _stored(['st, saint'])}

    def get_synonym(id, size):
        if id not in stored:
            raise NotFoundError('not found', MagicMock(status=404), {})
        return stored[id]

    client.synonyms.get_synonym.side_effect = get_synonym
    assert put_synonym_sets(client) == list(SYNONYM_SETS)
    put = client.synonyms.put_synonym.call_args_list[-1].kwargs
    assert put['synonyms_set'] == _stored(SYNONYM_SETS[put['id']])['synonyms_set']


def _error(status):
    return ApiError('search_phase_execution_exception', MagicMock(status=status), {})


@pytest.fixture
def sleeps(monkeypatch):
    """Return the delays waited between two attempts, without waiting."""
    delays = []
    monkeypatch.setattr(synonyms.time, 'sleep', delays.append)
    return delays


def _no_set_yet():
    client = MagicMock()
    client.synonyms.get_synonym.side_effect = NotFoundError(
        'not found', MagicMock(status=404), {}
    )
    return client


def test_a_set_is_written_again_while_its_index_is_not_ready(sleeps):
    client = _no_set_yet()
    client.synonyms.put_synonym.side_effect = [_error(503), _error(503), {}, {}]
    assert put_synonym_sets(client) == list(SYNONYM_SETS)
    first, second, third, _ = client.synonyms.put_synonym.call_args_list
    assert first.kwargs == second.kwargs == third.kwargs
    assert sleeps == [0.5, 0.5]


def test_a_write_gives_up_after_half_a_minute(sleeps):
    client = _no_set_yet()
    client.synonyms.put_synonym.side_effect = _error(503)
    with pytest.raises(ApiError):
        put_synonym_sets(client)
    assert client.synonyms.put_synonym.call_count == len(sleeps) + 1
    assert 29 <= sum(sleeps) <= 30


@pytest.mark.parametrize('call', ['get_synonym', 'put_synonym'])
def test_another_error_of_the_sets_is_raised_at_once(sleeps, call):
    client = _no_set_yet()
    refused = getattr(client.synonyms, call)
    refused.side_effect = _error(500)
    with pytest.raises(ApiError):
        put_synonym_sets(client)
    assert refused.call_count == 1
    assert sleeps == []


def test_a_set_is_read_again_while_its_index_is_not_ready(sleeps):
    client = MagicMock()
    not_ready = _error(503)
    answers = {
        name: [not_ready, _stored(rules)] for name, rules in SYNONYM_SETS.items()
    }

    def get_synonym(id, size):
        answer = answers[id].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    client.synonyms.get_synonym.side_effect = get_synonym
    assert put_synonym_sets(client) == []
