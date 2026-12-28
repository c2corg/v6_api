"""Links to documents of the site written as full addresses (moderation).

guidebook.document_links records them (is_url): the moderators list the
collaborative documents that write some, with the [[type/id|label]] each one
would become (markdown.site_links), and rewrite a document at once: a new
version by the moderator, in the feed as any edit. The links written in
outings and personal documents are left to their authors.
"""

import re
from collections import Counter

from sqlalchemy import func, select

from c2corg_api.httpexceptions import HTTPBadRequest, HTTPNotFound
from c2corg_api.markdown import get_text_references
from c2corg_api.markdown.site_links import (
    SITE_TYPES,
    rewrite_site_links,
    site_links,
)
from c2corg_api.models import DBSession
from c2corg_api.models.cache_version import update_cache_version
from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.document import Document, DocumentLocale
from c2corg_api.models.document_link import LINK_TYPE_NAMES, DocumentLink
from c2corg_api.models.feed import update_feed_document_update
from c2corg_api.models.route import RouteLocale
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import Int
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.views.document import update_version
from c2corg_api.views.document_links import collaborative
from c2corg_api.views.image_embeds import (
    LIMIT_DEFAULT,
    LIMIT_MAX,
    document_locales,
    title_fields,
)
from c2corg_api.views.markdown import markdown_keys
from c2corg_api.views.resource import write
from c2corg_api.web.responses.moderation import SiteAddressesRewritten

REWRITE_COMMENT = 'Links to the site written [[type/id|label]]'

# the table (not the subclass of DocumentLocale): the prefix of a route
_routes_locales = RouteLocale.__table__


def make_resolver(ids):
    """Return `document_id -> (link type, id)` for these documents (one query)."""
    # a merged document leads to its target; a document that does not exist
    # (any more), or of a type a [[...]] does not show: None
    ids = set(ids)
    if not ids:
        return lambda document_id: None
    rows = DBSession.execute(
        select(Document.document_id, Document.type, Document.redirects_to).where(
            Document.document_id.in_(ids)
        )
    ).all()
    targets = {row.redirects_to for row in rows if row.redirects_to}
    target_types = (
        dict(
            DBSession.execute(
                select(Document.document_id, Document.type).where(
                    Document.document_id.in_(targets),
                    Document.redirects_to.is_(None),
                )
            ).all()
        )
        if targets
        else {}
    )
    links = {}
    for document_id, document_type, redirects_to in rows:
        if redirects_to:
            document_id_shown = redirects_to
            document_type = target_types.get(redirects_to)
        else:
            document_id_shown = document_id
        name = LINK_TYPE_NAMES.get(document_type)
        if name:
            links[document_id] = (name, document_id_shown)
    return links.get


def make_titles(ids):
    """Return `(document_id, lang) -> title` for these documents (one query)."""
    # the title of a document as a label: in that lang if it has one, else in
    # the first of the default langs; a route's with its prefix (its main
    # waypoint), as the UI shows it; None: no title
    by_document = {}
    if ids:
        for document_id, lang, title, prefix in DBSession.execute(
            select(
                DocumentLocale.document_id,
                DocumentLocale.lang,
                DocumentLocale.title,
                _routes_locales.c.title_prefix,
            )
            .outerjoin(_routes_locales, _routes_locales.c.id == DocumentLocale.id)
            .where(DocumentLocale.document_id.in_(set(ids)))
        ):
            if title:
                shown = f'{prefix} : {title}' if prefix else title
                by_document.setdefault(document_id, {})[lang] = shown

    def title(document_id, lang):
        titles = by_document.get(document_id) or {}
        if lang in titles:
            return titles[lang]
        return next((titles[other] for other in default_langs if other in titles), None)

    return title


# any address of a page of a document of the site, however it is written (in
# a code block, a link with spaces, glued to other text, another page of the
# document...): what a moderator looks at when it is not rewritten; not in a
# word nor an address of another host (forum.camptocamp.org)
_ANY_SITE_ADDRESS_RE = re.compile(
    r'(?<![\w.\-/@])(?:https?://)?(?:(?:www|m)\.)?camptocamp\.org/'
    r'(?P<type>' + '|'.join(SITE_TYPES) + r')/(?P<id>\d+)'
    r'[^\s()<>\[\]"\'|`]*',
    re.IGNORECASE,
)

# what ends a sentence after an address, not a part of it
_TRAILING = '.,;:!?*_'

# why an address is left as it is: the document does not exist (any more),
# its text cannot be rewritten safely, or an address not understood (another
# page of the site, written oddly...)
MISSING = 'missing'
UNSAFE = 'unsafe'
NOT_UNDERSTOOD = 'not_understood'

# document ids are postgres integers
_MAX_DOCUMENT_ID = 2**31 - 1


def any_site_addresses(text):
    """Return the addresses of documents of the site in a text: [(address, id)]."""
    if not isinstance(text, str):
        return []
    return [
        (m.group(0).rstrip(_TRAILING), int(m.group('id')))
        for m in _ANY_SITE_ADDRESS_RE.finditer(text)
        if int(m.group('id')) <= _MAX_DOCUMENT_ID
    ]


def manual_addresses(document, resolve, rewrites):
    """Return the addresses left as they are: [{lang, field, address, reason}]."""
    # rewrites: document_rewrites(); an address of a text is left when its
    # text is unsafe, its document missing, or when it is not rewritten
    # (counted by document: an address written twice, rewritten once...)
    left = []
    for locale in document.locales:
        for key in markdown_keys(locale):
            found = any_site_addresses(getattr(locale, key))
            if not found:
                continue
            result = rewrites.get((locale.lang, key))
            rewritten = Counter()
            if result:
                rewritten.update(
                    int(link.split('#')[0].split('/')[1]) for _, link, _ in result[1]
                )
            for address, document_id in found:
                target = resolve(document_id)
                if result is None and (locale.lang, key) in rewrites:
                    reason = UNSAFE
                elif target is None:
                    reason = MISSING
                elif rewritten[target[1]] > 0:
                    rewritten[target[1]] -= 1
                    continue
                else:
                    reason = NOT_UNDERSTOOD
                left.append(
                    {
                        'lang': locale.lang,
                        'field': key,
                        'address': address,
                        'reason': reason,
                    }
                )
    return left


def _linked(documents):
    """Return the ids of the documents the addresses of these documents lead to."""
    return {
        document_id
        for document in documents
        for locale in document.locales
        for key in markdown_keys(locale)
        for _, document_id in any_site_addresses(getattr(locale, key))
    }


def _targets(resolve, linked):
    """Return the documents the links lead to (merge targets)."""
    return {target[1] for target in map(resolve, linked) if target}


def _text_rewrite(text, resolve, title=None):
    """Rewrite the site links of a text; (text, rewritten), None if unsafe, False."""
    # False: nothing to rewrite (links to missing documents only...). Unsafe:
    # the text would not then link the same documents (a link in a code block,
    # an odd markdown...), its images and other links unchanged: each link
    # rewritten replaces a link of the text, none added.
    new_text, rewritten = rewrite_site_links(text, resolve, title)
    if not rewritten:
        return False
    images, links, urls = get_text_references(text)
    new_images, new_links, new_urls = get_text_references(new_text)
    expected = Counter(links)
    for _, link, written in rewritten:
        link_type, link_id = link.split('#')[0].split('/')
        expected[(written[0], written[1], True)] -= 1
        expected[(link_type, int(link_id), False)] += 1
    if (
        any(count < 0 for count in expected.values())
        or +expected != Counter(new_links)
        or new_images != images
        or sorted(new_urls) != sorted(urls)
    ):
        return None
    return new_text, rewritten


def document_rewrites(document, resolve, titles=None):
    """Return the rewrites of the texts of a document: {(lang, key): result}."""
    # result: (new text, [(address, link, written)]), or None when not safe;
    # titles (make_titles): the labels of the addresses written alone, in the
    # lang of the text
    rewrites = {}
    for locale in document.locales:
        for key in markdown_keys(locale):
            text = getattr(locale, key)
            if isinstance(text, str) and site_links(text):
                title = (
                    (lambda target_id, lang=locale.lang: titles(target_id, lang))
                    if titles
                    else None
                )
                result = _text_rewrite(text, resolve, title)
                if result is not False:
                    rewrites[(locale.lang, key)] = result
    return rewrites


def _documents_ids(offset, limit):
    """Return (total, ids) of the collaborative documents writing site addresses."""
    base = (
        select(DocumentLink.document_id)
        .join(Document, Document.document_id == DocumentLink.document_id)
        .where(
            DocumentLink.is_url,
            Document.redirects_to.is_(None),
            collaborative(Document),
        )
        .distinct()
    )
    total = DBSession.execute(
        select(func.count()).select_from(base.subquery())
    ).scalar()
    ids = (
        DBSession.execute(
            base.order_by(DocumentLink.document_id.desc()).offset(offset).limit(limit)
        )
        .scalars()
        .all()
    )
    return total, ids


def list_site_addresses(offset, limit):
    """List the collaborative documents writing links to the site as addresses."""
    total, ids = _documents_ids(offset, limit)
    documents = [DBSession.get(Document, document_id) for document_id in ids]
    # every address, those rewritten and those left (manual_addresses)
    linked = _linked(documents)
    resolve = make_resolver(linked)
    labels = make_titles(_targets(resolve, linked))
    titles = document_locales(ids)
    entries = []
    for document in documents:
        rewrites = document_rewrites(document, resolve, labels)
        entries.append(
            {
                'document_id': document.document_id,
                'document_type': document.type,
                **title_fields(titles, document.document_id),
                # the links each text would get; unsafe: a text left as it is
                # (to edit by hand); manual: the addresses left as they are,
                # to look at
                'rewrites': [
                    {'lang': lang, 'field': key, 'address': address, 'link': link}
                    for (lang, key), result in sorted(rewrites.items())
                    if result
                    for address, link, _ in result[1]
                ],
                'unsafe': sorted(
                    {lang for (lang, _), result in rewrites.items() if result is None}
                ),
                'manual': manual_addresses(document, resolve, rewrites),
            }
        )
    return {'total': total, 'documents': entries}


def read_site_addresses(request):
    """List the collaborative documents writing links to the site as addresses."""
    # GET /documents/site-addresses?offset=0&limit=30
    validated = request.validated
    return list_site_addresses(
        validated.get('offset') or 0,
        min(validated.get('limit') or LIMIT_DEFAULT, LIMIT_MAX),
    )


def read_document_link(request):
    """Return a document as a [[type/id|label]] links it: its link and title."""
    # GET /documents/link/{id}?lang=fr: for an editor turning an address of
    # the site into a [[...]]: the real type (an address may have an old one:
    # /summits/12), the target of a merge, the title in that lang if any
    document_id = request.validated['id']
    link = make_resolver({document_id})(document_id)
    if link is None:
        raise HTTPNotFound('no such document')
    link_type, target_id = link
    lang = request.validated.get('lang')
    # the title and the prefix of a route (its main waypoint) of one locale:
    # in that lang if it has a title, else the first of the default langs
    asked = (
        DBSession.execute(
            select(DocumentLocale.title, _routes_locales.c.title_prefix)
            .outerjoin(_routes_locales, _routes_locales.c.id == DocumentLocale.id)
            .where(DocumentLocale.document_id == target_id, DocumentLocale.lang == lang)
        ).first()
        if lang
        else None
    )
    if asked and asked.title:
        title, prefix = asked.title, asked.title_prefix
    else:
        title, prefix = document_locales([target_id]).get(target_id, (None, None))
    target = DBSession.get(Document, target_id)
    return {
        'document_id': target_id,
        'link': f'{link_type}/{target_id}',
        'document_type': target.type,
        'title': title,
        'title_prefix': prefix,
    }


class RewriteSchema(Schema):
    document_id: Int


def _validate_document(request, **kwargs):
    """Check that the document is collaborative and shown (not merged)."""
    document_id = request.validated.get('document_id')
    if document_id is None:
        return
    document = DBSession.get(Document, document_id)
    if (
        document is None
        or document.redirects_to
        or not DBSession.execute(
            select(Document.document_id).where(
                Document.document_id == document_id, collaborative(Document)
            )
        ).first()
    ):
        request.errors.add('body', 'document_id', 'not a collaborative document')


@write(
    validators=[body_validator(RewriteSchema), _validate_document],
    permission='moderator',
    json=True,
)
def rewrite_site_addresses(request):
    """Rewrite the links to the site of a document [[type/id|label]]."""
    # `POST` `/documents/site-addresses/rewrite` {'document_id': ...}
    # A new version by the moderator, in the feed; the texts where it is not
    # safe are left as they are (listed in `unsafe`).
    document = DBSession.get(Document, request.validated['document_id'])
    linked = {
        document_id
        for locale in document.locales
        for key in markdown_keys(locale)
        for _, document_id in site_links(getattr(locale, key))
    }
    resolve = make_resolver(linked)
    rewrites = document_rewrites(
        document, resolve, make_titles(_targets(resolve, linked))
    )
    if not rewrites:
        raise HTTPBadRequest('no link to rewrite')
    unsafe = sorted({lang for (lang, _), result in rewrites.items() if result is None})
    if not any(rewrites.values()):
        # every candidate unsafe: said, no version
        return {'document_id': document.document_id, 'rewritten': 0, 'unsafe': unsafe}
    old_versions = document.get_versions()
    for locale in document.locales:
        for key in markdown_keys(locale):
            result = rewrites.get((locale.lang, key))
            if result:
                setattr(locale, key, result[0])
    DBSession.flush()
    update_types, changed_langs = document.get_update_type(old_versions)
    user_id = request.authenticated_userid
    update_version(document, user_id, REWRITE_COMMENT, update_types, changed_langs)
    update_feed_document_update(document, user_id, update_types)
    update_cache_version(document)
    notify_es_syncer(request.registry.queue_config)
    return {
        'document_id': document.document_id,
        'rewritten': sum(len(result[1]) for result in rewrites.values() if result),
        'unsafe': unsafe,
    }


# its answer, for the OpenAPI document (web.openapi.document_responses)
rewrite_site_addresses.response_schema = SiteAddressesRewritten
