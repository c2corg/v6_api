from elasticsearch_dsl import Text

from c2corg_api.models.article import ARTICLE_TYPE, Article
from c2corg_api.search.mapping import LANG_ANALYZERS, BaseMeta, SearchDocument
from c2corg_api.search.mapping_types import QEnum, QEnumArray, QueryableMixin
from c2corg_api.search.utils import to_plain_text


class SearchArticle(SearchDocument):
    class Meta(BaseMeta):
        doc_type = ARTICLE_TYPE

    activities = QEnumArray('act', model_field=Article.activities)
    article_categories = QEnumArray('acat', model_field=Article.categories)
    article_type = QEnum('atyp', model_field=Article.article_type)

    FIELDS = ['activities', 'article_type']

    @staticmethod
    def to_search_document(document, index):
        search_document = SearchDocument.to_search_document(document, index)

        if document.redirects_to:
            return search_document

        search_document['article_categories'] = document.categories

        # the summary and the description, one field per language, stemmed
        for locale in document.locales:
            text = to_plain_text(locale.summary, locale.description)
            if text:
                search_document['content_' + locale.lang] = text

        SearchDocument.copy_fields(search_document, document, SearchArticle.FIELDS)

        return search_document


# the text of the article, searched after its title (get_text_query)
for _lang, _analyzer in LANG_ANALYZERS.items():
    SearchArticle._doc_type.mapping.field(
        f'content_{_lang}',
        Text(
            analyzer=f'{_analyzer}_heavy', search_analyzer=f'{_analyzer}_heavy_search'
        ),
    )

SearchArticle.queryable_fields = QueryableMixin.get_queryable_fields(SearchArticle)
