"""The sitemaps: as JSON for the UI, and as XML for the search engines."""
# The routes call the functions of views/ through web.handlers, as the
# document routes do (#2365). Their parameters are typed
# (#2512).

from typing import Annotated

from fastapi import Depends, Path, Request

from c2corg_api.views.sitemap import list_sitemaps, read_sitemap
from c2corg_api.views.sitemap_xml import list_sitemaps_xml, read_sitemap_xml
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.handlers import serve_read, typed_values
from c2corg_api.web.params import DocType, natural
from c2corg_api.web.responses.sitemaps import (
    SITEMAP_INDEX_XML,
    SITEMAP_XML,
    Sitemap,
    Sitemaps,
)

User = Annotated[CurrentUser | None, Depends(current_user)]
DocumentType = Annotated[DocType, Path(description='The document type.')]
Page = Annotated[natural('i'), Path(description='The number of the sitemap, from 0.')]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    methods = ['GET', 'HEAD']
    for path, endpoint, summary in (
        ('/sitemaps', sitemap_index, 'List the sitemaps of each document type'),
        ('/sitemaps/{doc_type}/{i:int}', sitemap, 'List the documents of a sitemap'),
        ('/sitemaps.xml', sitemap_index_xml, 'Get the sitemap index, in XML'),
        ('/sitemaps.xml/{doc_type}/{i:int}.xml', sitemap_xml, 'Get a sitemap, in XML'),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=methods,
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.SERVICE],
        )


def sitemap_index(request: Request, user: User):
    """Return the URLs of the sitemaps."""
    return serve_read(request, user, [], list_sitemaps)


# `i` before `doc_type`: its error comes first, as its validator did
def sitemap(request: Request, user: User, i: Page, doc_type: DocumentType):
    """Return the pages of a sitemap."""
    validated = {'i': i, 'doc_type': doc_type}
    return serve_read(request, user, [typed_values(validated)], read_sitemap)


def sitemap_index_xml(request: Request, user: User):
    """Return the sitemap index file."""
    return serve_read(request, user, [], list_sitemaps_xml)


def sitemap_xml(request: Request, user: User, i: Page, doc_type: DocumentType):
    """Return a sitemap file."""
    validated = {'i': i, 'doc_type': doc_type}
    return serve_read(request, user, [typed_values(validated)], read_sitemap_xml)


for endpoint in (sitemap_index, sitemap, sitemap_index_xml, sitemap_xml):
    # described in the OpenAPI document (see web.openapi)
    endpoint.described = True

# the answers, for the OpenAPI document (web.responses): JSON, and XML
sitemap_index.response_schema = Sitemaps
sitemap.response_schema = Sitemap
sitemap_index_xml.raw_answer = SITEMAP_INDEX_XML
sitemap_xml.raw_answer = SITEMAP_XML
