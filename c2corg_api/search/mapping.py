import json

from elasticsearch.dsl import Document as EsDocument
from elasticsearch.dsl import GeoPoint, Long, Text

from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.common.sortable_search_attributes import sortable_quality_types
from c2corg_api.models.document import Document
from c2corg_api.search.context import get_context
from c2corg_api.search.mapping_types import Enum, QEnumArray, QEnumRange, QLong


class BaseMeta:
    # the '_all' field no longer exists since ElasticSearch 6, there is nothing
    # to disable
    pass


# for the title fields a simpler analyzer is used.
# the configuration is based on the one by Photon:
# https://github.com/komoot/photon/blob/master/es/mappings.json
# https://github.com/komoot/photon/blob/master/es/index_settings.json
def default_title_field(lang: None):
    if lang is None:
        return Text(
            index=False,
            fields={
                'ngram': Text(analyzer='index_ngram', search_analyzer='search_ngram'),
                'raw': Text(analyzer='index_raw', search_analyzer='search_raw'),
            },
        )
    else:
        return Text(
            index=False,
            fields={
                'ngram': Text(analyzer='index_ngram', search_analyzer='search_ngram'),
                'raw': Text(analyzer='index_raw', search_analyzer='search_raw'),
                'contentheavy': Text(
                    analyzer=f'{lang}_heavy', search_analyzer=f'{lang}_heavy_search'
                ),
            },
        )


# the language analyzers of the full text fields (`content_<lang>`)
LANG_ANALYZERS = {
    'fr': 'french',
    'it': 'italian',
    'de': 'german',
    'en': 'english',
    'es': 'spanish',
    'ca': 'catalan',
    'eu': 'basque',
    'sl': 'slovene',
    'zh': 'chinois',
}


def context_field():
    """Return the field of what a document is about besides its title.

    Whole words (the raw analyzers, no ngram) and no norms: the length of the
    text does not matter. See search/context.py.
    """
    return Text(analyzer='index_raw', search_analyzer='search_raw', norms=False)


class SearchDocument(EsDocument):
    """The base ElasticSearch mapping for documents.

    Each document type has its own specific mapping.

    We are using the "one language per field" strategy, for example for the
    title field we have a field for each language: title_en, title_fr, ...
    See also:
    https://www.elastic.co/guide/en/elasticsearch/guide/current/one-lang-fields.html

    For the search a different analyzer is used than for the indexing. This is
    because the index analyzer uses n-grams, while the search words should
    not be cut into n-gram tokens.
    See also:
    https://www.elastic.co/guide/en/elasticsearch/guide/current/_index_time_search_as_you_type.html
    """

    class Meta(BaseMeta):
        pass

    id = Long()
    # not named doc_type: that is no longer a reserved name, but the type of the
    # document is stored in a regular field since indices have a single type
    c2corg_doc_type = Enum()
    quality = QEnumRange(
        'qa', model_field=Document.quality, enum_mapper=sortable_quality_types
    )
    available_locales = QEnumArray('l', enum=default_langs)
    geom = GeoPoint()

    # array of area ids
    areas = QLong('a', is_id=True)

    # fr
    title_fr = default_title_field('french')
    summary_fr = Text(analyzer='index_french', search_analyzer='search_french')
    description_fr = Text(analyzer='index_french', search_analyzer='search_french')

    # it
    title_it = default_title_field('italian')
    summary_it = Text(analyzer='index_italian', search_analyzer='search_italian')
    description_it = Text(analyzer='index_italian', search_analyzer='search_italian')

    # de
    title_de = default_title_field('german')
    summary_de = Text(analyzer='index_german', search_analyzer='search_german')
    description_de = Text(analyzer='index_german', search_analyzer='search_german')

    # en
    title_en = default_title_field('english')
    summary_en = Text(analyzer='index_english', search_analyzer='search_english')
    description_en = Text(analyzer='index_english', search_analyzer='search_english')

    # es
    title_es = default_title_field('spanish')
    summary_es = Text(analyzer='index_spanish', search_analyzer='search_spanish')
    description_es = Text(analyzer='index_spanish', search_analyzer='search_spanish')

    # ca
    title_ca = default_title_field('catalan')
    summary_ca = Text(analyzer='index_catalan', search_analyzer='search_catalan')
    description_ca = Text(analyzer='index_catalan', search_analyzer='search_catalan')

    # eu
    title_eu = default_title_field('basque')
    summary_eu = Text(analyzer='index_basque', search_analyzer='search_basque')
    description_eu = Text(analyzer='index_basque', search_analyzer='search_basque')

    # sl
    title_sl = default_title_field('slovene')
    summary_sl = Text(analyzer='index_slovene', search_analyzer='search_slovene')
    description_sl = Text(analyzer='index_slovene', search_analyzer='search_slovene')

    # zh
    title_zh = default_title_field('chinois')
    summary_zh = Text(analyzer='index_chinois', search_analyzer='search_chinois')
    description_zh = Text(analyzer='index_chinois', search_analyzer='search_chinois')

    @staticmethod
    def to_search_document(document, index, include_areas=True):
        search_document = {
            '_index': index,
            '_id': document.document_id,
            'id': document.document_id,
        }

        if document.redirects_to:
            # remove merged documents from the index
            search_document['_op_type'] = 'delete'
        else:
            search_document['_op_type'] = 'index'
            search_document['c2corg_doc_type'] = document.type

            available_locales = []
            for locale in document.locales:
                available_locales.append(locale.lang)
                search_document['title_' + locale.lang] = locale.title
            search_document['available_locales'] = available_locales

            # not `summary_<lang>` and `description_<lang>` (see the mapping): the
            # articles have their text in `content_<lang>` (SearchArticle)
            context, context_kind = get_context(document)
            if context:
                search_document['context'] = context
            if context_kind:
                search_document['context_kind'] = context_kind

            if document.quality:
                search_document['quality'] = sortable_quality_types[document.quality]

            if document.geometry:
                search_document['geom'] = SearchDocument.get_geometry(document.geometry)

            areas = []
            if include_areas:
                for area in document._areas:
                    areas.append(area.document_id)
            search_document['areas'] = areas

        return search_document

    @staticmethod
    def get_geometry(geometry):
        if geometry.lon_lat:
            geojson = json.loads(geometry.lon_lat)
            return geojson['coordinates']
        else:
            return None

    @staticmethod
    def has_track(document):
        """Return whether the document has a track (`geom_detail`), not only a point.

        `has_geom_detail` is read from the database with the geometry: the track
        itself is large, and is not loaded to index a document.
        """
        return bool(document.geometry and document.geometry.has_geom_detail)

    @staticmethod
    def copy_fields(search_document, document, fields):
        for field in fields:
            search_document[field] = getattr(document, field)

    @staticmethod
    def copy_enum_range_fields(search_document, document, fields, search_model):
        search_fields = search_model._doc_type.mapping
        for field in fields:
            search_field = search_fields[field]
            enum_mapper = search_field._enum_mapper
            val = getattr(document, field)

            if val:
                if not isinstance(val, str):
                    search_document[field] = [enum_mapper[v] for v in val]
                else:
                    search_document[field] = enum_mapper[val]


"""To support partial-matching required for the autocomplete search, we
have to set up a n-gram filter for each language analyzer. See also:
https://www.elastic.co/guide/en/elasticsearch/guide/current/_index_time_search_as_you_type.html
The original definitions of the analyzers are taken from here:
https://www.elastic.co/guide/en/elasticsearch/reference/current/analysis-lang-analyzer.html
"""
analysis_settings = {
    'filter': {
        'autocomplete_filter': {
            'type': 'edge_ngram',
            'min_gram': '2',
            'max_gram': '15',
            'token_chars': ['letter', 'digit'],
        },
        # filters for the english analyzers
        'english_stop': {'type': 'stop', 'stopwords': '_english_'},
        'english_stemmer': {'type': 'stemmer', 'language': 'english'},
        'english_possessive_stemmer': {
            'type': 'stemmer',
            'language': 'possessive_english',
        },
        # filters for the french analyzers
        'french_elision': {
            'type': 'elision',
            'articles_case': True,
            'articles': [
                'l',
                'm',
                't',
                'qu',
                'n',
                's',
                'j',
                'd',
                'c',
                'jusqu',
                'quoiqu',
                'lorsqu',
                'puisqu',
            ],
        },
        'french_stop': {'type': 'stop', 'stopwords': '_french_'},
        'french_stemmer': {'type': 'stemmer', 'language': 'light_french'},
        # filters for the german analyzers
        'german_stop': {'type': 'stop', 'stopwords': '_german_'},
        'german_stemmer': {'type': 'stemmer', 'language': 'light_german'},
        # filters for the italian analyzers
        'italian_elision': {
            'type': 'elision',
            'articles_case': True,
            'articles': [
                'c',
                'l',
                'all',
                'dall',
                'dell',
                'nell',
                'sull',
                'coll',
                'pell',
                'gl',
                'agl',
                'dagl',
                'degl',
                'negl',
                'sugl',
                'un',
                'm',
                't',
                's',
                'v',
                'd',
            ],
        },
        'italian_stop': {'type': 'stop', 'stopwords': '_italian_'},
        'italian_stemmer': {'type': 'stemmer', 'language': 'light_italian'},
        # filters for the spanish analyzers
        'spanish_stop': {'type': 'stop', 'stopwords': '_spanish_'},
        'spanish_stemmer': {'type': 'stemmer', 'language': 'light_spanish'},
        # filters for the catalan analyzers
        'catalan_elision': {
            'type': 'elision',
            'articles_case': True,
            'articles': ['d', 'l', 'm', 'n', 's', 't'],
        },
        'catalan_stop': {'type': 'stop', 'stopwords': '_catalan_'},
        'catalan_stemmer': {'type': 'stemmer', 'language': 'catalan'},
        # filters for the basque analyzers
        'basque_stop': {'type': 'stop', 'stopwords': '_basque_'},
        'basque_stemmer': {'type': 'stemmer', 'language': 'basque'},
        # the synonyms of the search analyzers, see search/synonyms.py. Updateable:
        # the rules can change without a reindex (only in search analyzers)
        'abbreviations': {
            'type': 'synonym_graph',
            'synonyms_set': 'c2corg-abbreviations',
            'updateable': True,
        },
        'raw_synonyms': {
            'type': 'synonym_graph',
            'synonyms_set': 'c2corg-raw-synonyms',
            'updateable': True,
        },
    },
    'similarity': {'c2corgsimilarity': {'type': 'BM25'}},
    'char_filter': {
        'punctuationgreedy': {'type': 'pattern_replace', 'pattern': '[\\.,]'},
        # what `word_delimiter` splits at the index time: "MontBlanc". The search
        # analyzers cannot use it before the synonyms (see below)
        'camel_case': {
            'type': 'pattern_replace',
            'pattern': '(\\p{Ll})(\\p{Lu})',
            'replacement': '$1 $2',
        },
    },
    'analyzer': {
        'index_ngram': {
            'char_filter': ['punctuationgreedy'],
            'filter': [
                'word_delimiter',
                'lowercase',
                'icu_folding',
                'autocomplete_filter',
            ],
            'tokenizer': 'icu_tokenizer',
        },
        'search_ngram': {
            'char_filter': ['punctuationgreedy'],
            'filter': ['word_delimiter', 'lowercase', 'icu_folding', 'unique'],
            'tokenizer': 'standard',
        },
        'index_raw': {
            'char_filter': ['punctuationgreedy'],
            'filter': ['word_delimiter', 'lowercase', 'asciifolding', 'unique'],
            'tokenizer': 'standard',
        },
        # The search analyzer expands the synonyms. ElasticSearch refuses
        # `word_delimiter` and `unique` before a synonym filter (they cannot parse
        # the rules), so the splitting is done after it, by the graph version
        # of `word_delimiter` (the same splits), and `camel_case` does the one that
        # needs the case before `lowercase`.
        'search_raw': {
            'char_filter': ['punctuationgreedy', 'camel_case'],
            'filter': [
                'lowercase',
                'asciifolding',
                'raw_synonyms',
                'word_delimiter_graph',
                'unique',
            ],
            'tokenizer': 'standard',
        },
        'index_english': {
            'type': 'custom',
            'tokenizer': 'standard',
            'filter': [
                'english_possessive_stemmer',
                'lowercase',
                'english_stop',
                'english_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_english': {
            'type': 'custom',
            'tokenizer': 'standard',
            'filter': [
                'english_possessive_stemmer',
                'lowercase',
                'english_stop',
                'english_stemmer',
            ],
        },
        'index_french': {
            'tokenizer': 'standard',
            'filter': [
                'french_elision',
                'lowercase',
                'french_stop',
                'french_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_french': {
            'tokenizer': 'standard',
            'filter': [
                'french_elision',
                'lowercase',
                'french_stop',
                'french_stemmer',
                'autocomplete_filter',
            ],
        },
        'index_german': {
            'tokenizer': 'standard',
            'filter': [
                'lowercase',
                'german_stop',
                'german_normalization',
                'german_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_german': {
            'tokenizer': 'standard',
            'filter': [
                'lowercase',
                'german_stop',
                'german_normalization',
                'german_stemmer',
            ],
        },
        'index_italian': {
            'tokenizer': 'standard',
            'filter': [
                'italian_elision',
                'lowercase',
                'italian_stop',
                'italian_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_italian': {
            'tokenizer': 'standard',
            'filter': [
                'italian_elision',
                'lowercase',
                'italian_stop',
                'italian_stemmer',
            ],
        },
        'index_spanish': {
            'tokenizer': 'standard',
            'filter': [
                'lowercase',
                'spanish_stop',
                'spanish_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_spanish': {
            'tokenizer': 'standard',
            'filter': ['lowercase', 'spanish_stop', 'spanish_stemmer'],
        },
        'index_catalan': {
            'tokenizer': 'standard',
            'filter': [
                'catalan_elision',
                'lowercase',
                'catalan_stop',
                'catalan_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_catalan': {
            'tokenizer': 'standard',
            'filter': [
                'catalan_elision',
                'lowercase',
                'catalan_stop',
                'catalan_stemmer',
            ],
        },
        'index_basque': {
            'tokenizer': 'standard',
            'filter': [
                'lowercase',
                'basque_stop',
                'basque_stemmer',
                'autocomplete_filter',
            ],
        },
        'search_basque': {
            'tokenizer': 'standard',
            'filter': ['lowercase', 'basque_stop', 'basque_stemmer'],
        },
        'french_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': [
                'french_elision',
                'french_stop',
                'icu_folding',
                'lowercase',
                'french_stemmer',
            ],
        },
        'german_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': ['german_stop', 'german_stemmer', 'lowercase', 'icu_folding'],
        },
        'english_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': [
                'english_possessive_stemmer',
                'english_stop',
                'lowercase',
                'icu_folding',
            ],
        },
        'italian_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': [
                'italian_elision',
                'italian_stop',
                'lowercase',
                'icu_folding',
                'italian_stemmer',
            ],
        },
        'spanish_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': ['lowercase', 'spanish_stop', 'spanish_stemmer', 'icu_folding'],
        },
        'catalan_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': [
                'catalan_elision',
                'lowercase',
                'catalan_stop',
                'catalan_stemmer',
                'icu_folding',
            ],
        },
        'basque_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': ['lowercase', 'basque_stop', 'basque_stemmer', 'icu_folding'],
        },
        'index_slovene': {
            'type': 'custom',
            'tokenizer': 'standard',
            'filter': ['autocomplete_filter', 'lowercase'],
        },
        'search_slovene': {
            'type': 'custom',
            'tokenizer': 'standard',
            'filter': ['lowercase'],
        },
        'slovene_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': ['lowercase', 'icu_folding'],
        },
        'index_chinois': {
            'type': 'custom',
            'tokenizer': 'standard',
            'filter': ['autocomplete_filter'],
        },
        'search_chinois': {
            'type': 'custom',
            'tokenizer': 'standard',
            'filter': ['lowercase'],
        },
        'chinois_heavy': {
            'tokenizer': 'icu_tokenizer',
            'filter': ['lowercase', 'icu_folding'],
        },
    },
}


def _heavy_search_filters(filters):
    """Return the filters of a `<lang>_heavy` analyzer, with the abbreviations.

    They go right before the stemmer, which must see the expansion ("saint" is
    stemmed like the one of the titles), once the words are lowercase. Without such
    a stemmer: at the end.
    """
    filters = list(filters)
    for index, name in enumerate(filters):
        if name.endswith('_stemmer') and 'lowercase' in filters[:index]:
            return [*filters[:index], 'abbreviations', *filters[index:]]
    return [*filters, 'abbreviations']


# the analyzer of the queries on the `contentheavy` fields
analysis_settings['analyzer'].update(
    {
        f'{name}_search': {
            **analyzer,
            'filter': _heavy_search_filters(analyzer['filter']),
        }
        for name, analyzer in list(analysis_settings['analyzer'].items())
        if name.endswith('_heavy')
    }
)
