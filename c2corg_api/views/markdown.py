import re
from datetime import UTC, datetime

from sqlalchemy import inspect, select

from c2corg_api.httpexceptions import HTTPBadRequest
from c2corg_api.linkcheck.rel import credited_urls, text_urls
from c2corg_api.markdown import (
    MAX_MARKDOWN_LENGTH,
    get_text_references,
    get_url_host,
    parse_code,
)
from c2corg_api.markdown.img import (
    IMG_ID_RE,
    make_image_size_resolver,
    make_image_url_resolver,
)
from c2corg_api.models import DBSession
from c2corg_api.models.document import Document
from c2corg_api.models.document_link import LINK_TYPE_NAMES, DocumentLink
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.image import get_shown_images
from c2corg_api.models.image_embed import ImageEmbed

# locale properties that must not be cooked by markdown parser
NOT_MARKDOWN_PROPERTY = {
    'lang',
    'version',
    'title',
    'slope',
    'conditions_levels',
    'topic_id',
    'participants',
}

# a text that may show images or have links: parsed to know (a loose
# pattern; the parser finds the links, see markdown.get_text_references)
_REFERENCES_HINT_RE = re.compile(r'\[img=|\[\[|https?://', re.IGNORECASE)

# loose pattern of the ids of the [[type/id|label]] links, before parsing
WIKILINK_ID_RE = re.compile(r'\[\[[a-z]+/(\d+)')

# document ids are postgres integers, larger values can't be queried
_MAX_DOCUMENT_ID = 2**31 - 1

# the URL of the image server (setting image_url), set by the application
_image_url = None


def configure_image_url(settings):
    """Link the images of the cooked HTML to the image server, if configured."""
    global _image_url
    _image_url = settings.get('image_url') or None


def too_long_texts(data):
    """Return the keys of the texts of `data` longer than the parser takes."""
    return [
        key
        for key, value in data.items()
        if isinstance(value, str) and len(value) > MAX_MARKDOWN_LENGTH
    ]


def check_text_lengths(document):
    """Refuse a document (dict) with a text of a locale too long to parse."""
    for locale in document.get('locales') or ():
        keys = too_long_texts(locale)
        if keys:
            raise HTTPBadRequest(
                f'locales.{keys[0]}: longer than {MAX_MARKDOWN_LENGTH} characters'
            )


def cook(data):
    image_url_resolver, image_size_resolver = _get_image_resolvers(data)
    link_type_resolver = _get_link_type_resolver(data)
    credited = _get_credited_urls(data)

    result = {}
    for key in data:
        if key not in NOT_MARKDOWN_PROPERTY and data[key]:
            result[key] = parse_code(
                data[key],
                image_url_resolver,
                image_size_resolver,
                link_type_resolver,
                credited,
            )
        else:
            result[key] = data[key]

    return result


def _get_credited_urls(data):
    """Return the URLs of other sites of `data` the search engines may credit."""
    # in one query: their links get no rel="nofollow ugc" (see linkcheck.rel)
    texts = [
        value
        for key, value in data.items()
        if key not in NOT_MARKDOWN_PROPERTY and isinstance(value, str)
    ]
    return credited_urls(DBSession, text_urls(texts), datetime.now(UTC))


def _get_link_type_resolver(data):
    """Resolve the types of the documents of the [[type/id|label]] links."""
    # in one query: a link with a wrong or old type (v5 "summits", "route"...)
    # leads to the document of its id all the same; it is listed as broken to
    # be corrected (see views.document_links). Unknown ids keep their type.
    ids = set()
    for key, value in data.items():
        if key not in NOT_MARKDOWN_PROPERTY and isinstance(value, str):
            ids.update(int(i) for i in WIKILINK_ID_RE.findall(value))
    ids = {i for i in ids if i <= _MAX_DOCUMENT_ID}
    if not ids:
        return None
    types = dict(
        DBSession.execute(
            select(Document.document_id, Document.type).where(
                Document.document_id.in_(ids)
            )
        ).all()
    )
    names = {i: LINK_TYPE_NAMES.get(t) for i, t in types.items()}
    return names.get


def _get_image_resolvers(data):
    """Resolve the images embedded in `data` in one query: URL and size."""
    # this lets the cooked HTML link them directly on the media server, and
    # give the size of their original. Unknown images are left out: their
    # <img> only get the c2c:url-proxy attribute. Merged images get the URL
    # and size of the image they redirect to.
    image_ids = set()
    for key, value in data.items():
        if key not in NOT_MARKDOWN_PROPERTY and isinstance(value, str):
            image_ids.update(int(i) for i in IMG_ID_RE.findall(value))
    image_ids = {i for i in image_ids if i <= _MAX_DOCUMENT_ID}
    if not image_ids:
        return None, None

    images = get_shown_images(image_ids)
    sizes = {i: (width, height) for i, (_, width, height) in images.items()}
    filenames = {i: filename for i, (filename, _, _) in images.items()}
    url_resolver = (
        make_image_url_resolver(_image_url, filenames) if _image_url else None
    )
    return url_resolver, make_image_size_resolver(sizes)


def get_locale_image_ids(locale):
    """Return the ids of the images shown in the texts of a locale (model)."""
    return get_locale_references(locale)[0]


def markdown_keys(locale):
    """Return the names of the texts of a locale (model) that cook() cooks."""
    return [
        attribute.key
        for attribute in inspect(locale).mapper.column_attrs
        if attribute.key not in NOT_MARKDOWN_PROPERTY and attribute.key != 'type'
    ]


def get_locale_references(locale):
    """Return the images shown and the links of a locale: (ids, links, urls)."""
    # the texts cook() cooks: the string columns of the locale, but the ones
    # that are not markdown and the polymorphic type. The links are
    # (type as written, id, written as a URL), see get_text_references, the
    # urls the links to other sites.
    image_ids = set()
    links = {}
    urls = set()
    for key in markdown_keys(locale):
        value = getattr(locale, key)
        # no image tag nor link: skip the parser, the costly part
        if isinstance(value, str) and _REFERENCES_HINT_RE.search(value):
            ids, text_links, text_urls = get_text_references(value)
            image_ids.update(ids)
            urls.update(text_urls)
            for target_type, target_id, is_url in text_links:
                # a link written both ways counts as [[type/id|label]]
                link = (target_id, target_type)
                links[link] = links.get(link, True) and is_url
    # larger ids can't be documents, cook() leaves them out too
    return (
        {i for i in image_ids if i <= _MAX_DOCUMENT_ID},
        {link: is_url for link, is_url in links.items() if link[0] <= _MAX_DOCUMENT_ID},
        urls,
    )


def update_text_references(locales, user_id=None, record_new=True):
    """Store the images shown and the links of these locales."""
    # The links to other sites keep when and by whom they were added to a
    # text; a link new to it is added now by `user_id` (the author of the
    # version), or with no date when not `record_new` (a restore, a rebuild:
    # not added by anyone now).
    locales = list(locales)
    if not locales:
        return
    ids = [locale.id for locale in locales]
    embeds = ImageEmbed.__table__
    links = DocumentLink.__table__
    external_links = ExternalLink.__table__
    added = {
        (row.document_locale_id, row.url): (row.added_at, row.added_by)
        for row in DBSession.execute(
            select(
                external_links.c.document_locale_id,
                external_links.c.url,
                external_links.c.added_at,
                external_links.c.added_by,
            ).where(external_links.c.document_locale_id.in_(ids))
        )
    }
    now = datetime.now(UTC) if record_new else None
    for table in (embeds, links, external_links):
        DBSession.execute(table.delete().where(table.c.document_locale_id.in_(ids)))
    embed_rows = []
    link_rows = []
    external_rows = []
    for locale in locales:
        image_ids, locale_links, urls = get_locale_references(locale)
        common = {
            'document_locale_id': locale.id,
            'document_id': locale.document_id,
            'lang': locale.lang,
        }
        embed_rows += [{**common, 'image_id': i} for i in sorted(image_ids)]
        link_rows += [
            {
                **common,
                'target_id': target_id,
                'target_type': target_type[:20],
                'is_url': is_url,
            }
            for (target_id, target_type), is_url in sorted(locale_links.items())
        ]
        for url in sorted(urls):
            added_at, added_by = added.get(
                (locale.id, url), (now, user_id if record_new else None)
            )
            external_rows.append(
                {
                    **common,
                    'url': url,
                    'host': get_url_host(url),
                    'added_at': added_at,
                    'added_by': added_by,
                }
            )
    for table, rows in (
        (embeds, embed_rows),
        (links, link_rows),
        (external_links, external_rows),
    ):
        if rows:
            DBSession.execute(table.insert(), rows)
