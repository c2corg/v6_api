"""The answers of the sitemaps as JSON (web.sitemaps), and as XML."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from c2corg_api.models.common import document_types
from c2corg_api.web.responses import Inline, RawAnswer, ResponseModel

# the types of the sitemaps: every document type but the user profiles
SitemapType = Literal[
    tuple(t for t in document_types.ALL if t != document_types.USERPROFILE_TYPE)
]


class SitemapReference(Inline):
    """A sitemap."""

    url: str = Field(description='Its path, e.g. `/sitemaps/w/0`.')
    doc_type: SitemapType
    i: int = Field(description='Its number, from 0.')


class Sitemaps(ResponseModel):
    """The sitemaps of each document type, 45000 locales each."""

    sitemaps: list[SitemapReference]


class SitemapPage(Inline):
    """A locale of a document."""

    document_id: int
    lang: str
    title: str
    lastmod: datetime = Field(description='The last change of the document.')
    title_prefix: str | None = Field(
        None, description='The prefix of the title of a route (routes only).'
    )


class Sitemap(ResponseModel):
    """The locales of a sitemap, by document id and language."""

    pages: list[SitemapPage]


SITEMAP_INDEX_XML = RawAnswer(
    description='The sitemap index ([sitemaps.org]'
    '(https://www.sitemaps.org/protocol.html)): the URL of each sitemap.',
    media_type='text/xml',
    schema={'type': 'string'},
)
SITEMAP_XML = RawAnswer(
    description='A sitemap ([sitemaps.org]'
    '(https://www.sitemaps.org/protocol.html)): the URL of each page of the UI '
    'of its locales, and its last change.',
    media_type='text/xml',
    schema={'type': 'string'},
)
