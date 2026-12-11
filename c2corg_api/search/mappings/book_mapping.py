from c2corg_api.models.book import BOOK_TYPE, Book
from c2corg_api.search.mapping import BaseMeta, SearchDocument, context_field
from c2corg_api.search.mapping_types import QEnumArray, QueryableMixin


class SearchBook(SearchDocument):
    class Meta(BaseMeta):
        doc_type = BOOK_TYPE

    # what the document is about besides its title, see search/context.py
    context = context_field()
    context_kind = context_field()

    activities = QEnumArray('act', model_field=Book.activities)
    book_types = QEnumArray('btyp', model_field=Book.book_types)

    FIELDS = ['activities', 'book_types']

    @staticmethod
    def to_search_document(document, index):
        search_document = SearchDocument.to_search_document(document, index)

        if document.redirects_to:
            return search_document

        SearchDocument.copy_fields(search_document, document, SearchBook.FIELDS)

        return search_document


SearchBook.queryable_fields = QueryableMixin.get_queryable_fields(SearchBook)
