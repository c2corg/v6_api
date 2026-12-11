import json

import pytest

from c2corg_api.scripts.initializees import ES_MAPPINGS_DIR
from c2corg_api.search import elasticsearch_config, index_name
from c2corg_api.search.mapping import analysis_settings
from c2corg_api.search.synonyms import ABBREVIATIONS, ORIENTATIONS


def test_settings_file_is_the_analysis_settings():
    """The file is what the indices get, `analysis_settings` documents it."""
    path = ES_MAPPINGS_DIR / 'settings.json'
    assert json.loads(path.read_text(encoding='utf-8'))['analysis'] == analysis_settings


def test_synonyms_rules():
    assert analysis_settings['filter']['abbreviations']['synonyms'] == ABBREVIATIONS
    raw = analysis_settings['filter']['raw_synonyms']['synonyms']
    assert raw == ABBREVIATIONS + ORIENTATIONS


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
