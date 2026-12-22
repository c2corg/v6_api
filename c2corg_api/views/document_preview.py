import re

from sqlalchemy.sql.expression import and_

from c2corg_api.caching import cache_document_preview, get_or_create
from c2corg_api.httpexceptions import HTTPNotFound
from c2corg_api.models import DBSession
from c2corg_api.models.association import Association
from c2corg_api.models.cache_version import get_cache_key
from c2corg_api.models.document import (
    Document,
    DocumentLocale,
    get_available_langs,
)
from c2corg_api.models.document_history import get_creators
from c2corg_api.models.image import IMAGE_TYPE, Image
from c2corg_api.search.utils import to_plain_text
from c2corg_api.views import etag_cache
from c2corg_api.views.document_listings import get_documents_for_ids
from c2corg_api.views.document_schemas import truncate_text

# The preview of a document: what the UI shows in a popup when a link to the
# document is hovered. The document as in the listings, in one language, with a
# short summary and one image.

SUMMARY_MAX_LENGTH = 300

# The start of a text that is read for the summary, once what is not text is removed:
# the texts have no maximum length, and the time to make one plain may grow with the
# square of its length. The patterns below read the whole text: they stay on one line,
# or stop at the next image or bracket, for the same reason.
READ_MAX_LENGTH = 5000

# what is not a sentence at the start of a description: the headings, the lines
# of the pitches (L#, R#) and of the tables
_NOT_TEXT_LINE = re.compile(r'^[^\S\n]*(?:#.*|[LR]#.*|\|.*)$', re.MULTILINE)
# an image in the text, with its legend: [img=123 right/], [img=123]legend[/img]
_EMBEDDED_IMAGE = re.compile(
    r'\[img=[^\[\]]*/\]'
    # the legend may have links; not beyond the next image, for a tag never closed
    r'|\[img=[^\[\]]*\](?:(?:(?!\[img=)[\s\S])*?\[/img\])?'
)

# the start of a notice: !! (info), !!! (warning), !!!! (danger)
_NOTICE_MARK = re.compile(r'^[^\S\n]*!{2,4}[^\S\n]*', re.MULTILINE)
# a link: [[routes/12|a route]], [a route](http://...)
_LINK = re.compile(r'\[\[[^\[\]]*\]\]|\[[^\[\]]*\]\([^()]*\)')


def document_preview(request, documents_config):
    """Return the preview of a document in a language, or in the best other one."""
    document_id = request.validated['id']
    lang = request.validated['lang']

    def create_response():
        return load_document_preview(document_id, lang, documents_config)

    cache_key = get_cache_key(
        document_id, lang, document_type=documents_config.document_type
    )

    if not cache_key:
        raise HTTPNotFound(f'no version for document {document_id}')

    etag_cache(request, cache_key)

    return get_or_create(cache_document_preview, cache_key, create_response)


def load_document_preview(document_id, lang, documents_config):
    redirects_to = (
        DBSession.query(Document.redirects_to)
        .filter(Document.document_id == document_id)
        .filter(Document.type == documents_config.document_type)
        .scalar()
    )
    if redirects_to:
        return {
            'redirects_to': redirects_to,
            'available_langs': get_available_langs(redirects_to),
        }

    documents = get_documents_for_ids([document_id], lang, documents_config)[
        'documents'
    ]
    if not documents:
        raise HTTPNotFound('document not found')

    document = documents[0]
    for locale in document['locales']:
        locale['summary'] = _get_summary(document_id, locale)
    if documents_config.document_type == IMAGE_TYPE:
        document['image'] = {
            name: document[name]
            for name in ('document_id', 'filename', 'width', 'height')
        }
        # who uploaded it: its `author` is a free text, often empty
        document['creator'] = get_creators([document_id]).get(document_id)
    else:
        document['image'] = _get_image(document_id)
    return document


def _get_summary(document_id, locale):
    """Return the summary of a locale, else the start of its description."""
    summary = _shorten(locale.get('summary'))
    if summary:
        return summary

    description = (
        DBSession.query(DocumentLocale.description)
        .filter(DocumentLocale.document_id == document_id)
        .filter(DocumentLocale.lang == locale['lang'])
        .scalar()
    )
    return _shorten(_NOT_TEXT_LINE.sub('', description or ''))


def _shorten(text):
    text = _NOTICE_MARK.sub('', _EMBEDDED_IMAGE.sub('', text or ''))
    if len(text) > READ_MAX_LENGTH:
        text = text[: _get_read_length(text)]
    # the links before the cut: one cut in the middle would show its address
    return truncate_text(to_plain_text(text), SUMMARY_MAX_LENGTH)


def _get_read_length(text):
    """Return where to stop reading a long text: before a link, not in its middle."""
    start = text.rfind('[', 0, READ_MAX_LENGTH)
    if start > 0 and text[start - 1] == '[':
        start -= 1
    link = _LINK.match(text, start) if start >= 0 else None
    return start if link and link.end() > READ_MAX_LENGTH else READ_MAX_LENGTH


def _get_image(document_id):
    """Return the best image of a document: its quality, then the most recent."""
    image = (
        DBSession.query(Image.document_id, Image.filename, Image.width, Image.height)
        .join(
            Association,
            and_(
                Association.child_document_id == Image.document_id,
                Association.parent_document_id == document_id,
            ),
        )
        .filter(Image.redirects_to.is_(None))
        # the values of the enum are in order, from empty to great
        .order_by(
            Image.quality.desc(),
            Image.date_time.desc().nulls_last(),
            Image.document_id.desc(),
        )
        .first()
    )
    return dict(image._mapping) if image else None
