"""The read routes of the documents: listing, document, info and version."""
# The routes call the functions of views/ through web.handlers: the logic
# (caching, ETags, locales, associations, the listing filters) and the checks
# stayed the same while the routes moved (#2365).

from typing import Annotated

from fastapi import Depends, Path, Query, Request

from c2corg_api.security.rate_limiting import write_rate_limits
from c2corg_api.views.document import LIMIT_DEFAULT, LIMIT_MAX
from c2corg_api.web import examples
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.checks import permission_check
from c2corg_api.web.handlers import serve_read, serve_write, typed_values
from c2corg_api.web.params import (
    DocumentId,
    Lang,
    Limit,
    Offset,
    PathLang,
    VersionId,
)
from c2corg_api.web.responses import Empty
from c2corg_api.web.responses.document_writes import DocumentCreated
from c2corg_api.web.responses.documents import (
    Document,
    DocumentInfo,
    DocumentPreview,
    Documents,
    Version,
)
from c2corg_api.web.search_parameters import search_filter_parameters

User = Annotated[CurrentUser | None, Depends(current_user)]

# How the summaries of the routes of a type name its documents (one, all), and
# the tag of the routes (web.openapi_tags)
TYPES = {
    'areas': ('an area', 'the areas', tags.AREAS),
    'articles': ('an article', 'the articles', tags.ARTICLES),
    'books': ('a book', 'the books', tags.BOOKS),
    'images': ('an image', 'the images', tags.IMAGES),
    'maps': ('a topo map', 'the topo maps', tags.MAPS),
    'outings': ('an outing', 'the outings', tags.OUTINGS),
    'profiles': ('a user profile', 'the user profiles', tags.USERS),
    'routes': ('a route', 'the routes', tags.ROUTES),
    'waypoints': ('a waypoint', 'the waypoints', tags.WAYPOINTS),
    'xreports': (
        'an incident report',
        'the incident reports',
        tags.XREPORTS,
    ),
}


def include_document_type(
    app,
    prefix,
    reads,
    get_version=None,
    get_info=None,
    get_preview=None,
    listing_permission=None,
    doc_type=None,
    listing_parameters=(),
):
    """Add the read routes of a document type, served by its view classes.

    `listing_parameters`: the OpenAPI parameters of the listing of this type
    only, read by its view.
    """
    # reads: the functions of the listing and of a document of the type
    list_documents, get_one = reads
    one, all_, tag = TYPES[prefix]

    def listing(
        request: Request,
        user: User,
        _: Annotated[
            None,
            Depends(permission_check(listing_permission)),
        ],
        offset: Annotated[
            Offset | None,
            Query(
                description='The first document, from 0.',
                openapi_examples=examples.query_examples('offset'),
            ),
        ] = None,
        limit: Annotated[
            Limit | None,
            Query(
                description=f'How many documents: {LIMIT_DEFAULT} by default, '
                f'{LIMIT_MAX} at most. With `offset`, 10000 at most.',
                openapi_examples=examples.query_examples('limit'),
            ),
        ] = None,
        lang: Annotated[
            Lang | None,
            Query(
                alias='pl',
                description='The preferred language: the locale of each document '
                'in this language if it exists, else in the best other one.',
                openapi_examples=examples.query_examples('pl'),
            ),
        ] = None,
        q: Annotated[
            str | None,
            Query(
                description='Search the titles: in the preferred language if set.',
                openapi_examples=examples.query_examples('q', prefix),
            ),
        ] = None,
        bbox: Annotated[
            str | None,
            Query(
                description='Only the documents in this box: '
                '`xmin,ymin,xmax,ymax`, in EPSG:3857.',
                openapi_examples=examples.query_examples('bbox', prefix),
            ),
        ] = None,
        sort: Annotated[
            str | None,
            Query(
                description='Sort on these fields, comma separated; `-` before a '
                'field for the descending order. With a search only.'
            ),
        ] = None,
    ):
        # `q`, `bbox`, `sort` and the search filters are read by the view
        validated = {'offset': offset, 'limit': limit, 'lang': lang}
        return serve_read(request, user, [typed_values(validated)], list_documents)

    listing.described = True
    listing.response_schema = Documents

    def document(
        request: Request,
        user: User,
        id: DocumentId,
        lang: Annotated[
            Lang | None,
            Query(alias='l', description='Only the locale of this language.'),
        ] = None,
        cook: Annotated[
            Lang | None,
            Query(
                description='Only one locale, in this language if it exists, else '
                'in the best other one, with its Markdown rendered as HTML.'
            ),
        ] = None,
        e: Annotated[
            str,
            Query(
                description='Any other value than 0: the document as stored, for '
                'the edit form, not cached.'
            ),
        ] = '0',
        view: Annotated[
            str,
            Query(
                description='0: the read is not a view of the document by someone '
                '(a favourite, an offline copy, a print, a statistic...), not '
                'counted in its views (`view_count` of the outings).'
            ),
        ] = '1',
    ):
        # `e` and `view` are read by the view
        validated = {'id': id, 'lang': lang, 'cook': cook}
        return serve_read(request, user, [typed_values(validated)], get_one)

    # described in the OpenAPI document (see web.openapi)
    document.described = True
    document.response_schema = Document

    # read by the route inventory of the contract tests (routes.txt)
    listing.permission = listing_permission

    # Only numeric ids: the other paths (/images/list,
    # /routes/update_public_transportation_rating...) are other routes, and a
    # path with an id that is not a number is not found (404).
    methods = ['GET', 'HEAD']
    app.add_api_route(
        f'/{prefix}',
        listing,
        methods=methods,
        operation_id=f'list_{prefix}',
        summary=f'List or search {all_}',
        description='A page of documents, with their total. Without search '
        'parameters, the latest documents first. With any other parameter, a '
        'search in Elasticsearch.',
        tags=[tag],
        openapi_extra={
            'parameters': [*listing_parameters, *search_filter_parameters(doc_type)]
        },
    )
    app.add_api_route(
        f'/{prefix}/{{id:int}}',
        document,
        methods=methods,
        operation_id=f'get_{prefix}_document',
        summary=f'Get {one}',
        description='The document, with its locales and associations.',
        tags=[tag],
    )

    if get_info is not None:

        def info(request: Request, user: User, id: DocumentId, lang: PathLang):
            validated = {'id': id, 'lang': lang}
            return serve_read(request, user, [typed_values(validated)], get_info)

        info.described = True
        info.response_schema = DocumentInfo
        app.add_api_route(
            f'/{prefix}/{{id:int}}/{{lang}}/info',
            info,
            methods=methods,
            operation_id=f'get_{prefix}_info',
            summary=f'Get the title of {one} in a language',
            description='The title of the document in a language, for its URL: '
            'the locale in this language, else in the best other one. For a '
            'redirected document: the id and languages of the document it '
            'redirects to.',
            tags=[tag],
        )

    if get_preview is not None:

        def preview(request: Request, user: User, id: DocumentId, lang: PathLang):
            validated = {'id': id, 'lang': lang}
            return serve_read(request, user, [typed_values(validated)], get_preview)

        preview.described = True
        preview.response_schema = DocumentPreview
        app.add_api_route(
            f'/{prefix}/{{id:int}}/{{lang}}/preview',
            preview,
            methods=methods,
            operation_id=f'get_{prefix}_preview',
            summary=f'Get a preview of {one} in a language',
            description='What a popup shows of the document: its fields of the '
            'listings, with the locale in this language, else in the best other '
            'one, a short summary (the start of the description without one) and '
            'one image. For a redirected document: the id and languages of the '
            'document it redirects to.',
            tags=[tag],
        )

    if get_version is not None:

        def version(
            request: Request,
            user: User,
            id: DocumentId,
            lang: PathLang,
            version_id: Annotated[
                VersionId, Path(description='The id of the version.')
            ],
        ):
            validated = {'id': id, 'lang': lang, 'version_id': version_id}
            return serve_read(request, user, [typed_values(validated)], get_version)

        version.described = True
        version.response_schema = Version
        path = f'/{prefix}/{{id:int}}/{{lang}}/{{version_id:int}}'
        app.add_api_route(
            path,
            version,
            methods=methods,
            operation_id=f'get_{prefix}_version',
            summary=f'Get a version of {one}',
            description='The version of the document, with its locale in the language.',
            tags=[tag],
        )


def handler_arguments(function):
    """Return the validators, permission and content types of a write function."""
    # as declared by its @write decorator (views.resource.write)
    return function.checks


def include_handler_write(
    app,
    path,
    http_method,
    handler,
    validators,
    permission,
    content_types,
    *,
    tag,
    summary,
    operation_id=None,
    response_schema=None,
    body_examples=None,
):
    """Add a write route served by a handler of the validated request."""
    # the checks run in this order: rate limiting, content type, permission,
    # validators (web.handlers.serve_write); `tag` and `summary`: those of the
    # operation in the OpenAPI document (web.openapi_tags, docs/openapi.md);
    # `operation_id`: the name of the handler by default, another one for a
    # second route of the handler; `response_schema`: its answer, the
    # `response_schema` of the handler by default; `body_examples`: the
    # examples of its body (web.examples), the `body_examples` of the handler
    # by default

    async def endpoint(request: Request, user: User):
        return await serve_write(
            request, user, validators, handler, permission, content_types
        )

    # read by the route inventory of the contract tests (routes.txt)
    endpoint.permission = permission
    # the rate limits it counts in (serve_write), for the OpenAPI document
    endpoint.rate_limits = write_rate_limits(path, handler)
    # a role the view checks itself, for the OpenAPI document (web.openapi)
    endpoint.required_role = getattr(handler, 'required_role', None)
    # its answer, for the OpenAPI document (web.openapi.document_responses)
    if response_schema is None:
        response_schema = getattr(handler, 'response_schema', None)
    if response_schema is not None:
        endpoint.response_schema = response_schema
    # described in the OpenAPI document (see web.openapi), with its body when
    # it has one: the schema of its body validator; `write`: its path
    # parameters and its errors are added there, as the view reads them
    endpoint.described = True
    endpoint.write = True
    endpoint.body_schema = _body_schema(validators)
    if body_examples is None:
        body_examples = getattr(handler, 'body_examples', None)
    endpoint.body_examples = body_examples
    app.add_api_route(
        path,
        endpoint,
        methods=[http_method],
        operation_id=operation_id or handler.__name__,
        summary=summary,
        tags=[tag],
    )


def _body_schema(validators):
    """Return the schema of the body a route validates, or None."""
    # set by schemas.base.body_validator, or by `@write(body=...)`
    # (views.resource)
    return next((v.schema for v in validators if hasattr(v, 'schema')), None)


def include_document_writes(app, prefix, create, update):
    """Add the write routes of a document type, served by its functions."""
    # a numeric id only, as the read routes; no creation route if `create`
    # is None. Their answers are those of views.document.create_document and
    # put_document, which the functions of every type return; the examples
    # of their bodies are in web.examples
    one, _, tag = TYPES[prefix]
    routes = [
        (
            f'/{prefix}',
            'POST',
            create,
            DocumentCreated,
            f'Create {one}',
            examples.document_creation(prefix),
        ),
        (
            f'/{prefix}/{{id:int}}',
            'PUT',
            update,
            Empty,
            f'Update {one}',
            examples.document_update(prefix),
        ),
    ]
    for path, http_method, function, response_schema, summary, body_examples in routes:
        if function is not None:
            include_handler_write(
                app,
                path,
                http_method,
                function,
                *handler_arguments(function),
                tag=tag,
                summary=summary,
                response_schema=response_schema,
                body_examples=body_examples,
            )


def include(app):
    """Add the document routes moved to FastAPI."""
    # the reads and writes, served by the functions of the views
    from c2corg_api.models.common.document_types import (
        AREA_TYPE,
        ARTICLE_TYPE,
        BOOK_TYPE,
        IMAGE_TYPE,
        MAP_TYPE,
        OUTING_TYPE,
        ROUTE_TYPE,
        USERPROFILE_TYPE,
        WAYPOINT_TYPE,
        XREPORT_TYPE,
    )
    from c2corg_api.views import (
        area,
        article,
        book,
        image,
        outing,
        route,
        topo_map,
        user_profile,
        waypoint,
        xreport,
    )

    include_document_type(
        app,
        'books',
        (book.list_books, book.get_book),
        book.get_book_version,
        book.get_book_info,
        get_preview=book.get_book_preview,
        doc_type=BOOK_TYPE,
    )
    include_document_type(
        app,
        'articles',
        (article.list_articles, article.get_article),
        article.get_article_version,
        article.get_article_info,
        get_preview=article.get_article_preview,
        doc_type=ARTICLE_TYPE,
    )
    include_document_type(
        app,
        'areas',
        (area.list_areas, area.get_area),
        area.get_area_version,
        area.get_area_info,
        doc_type=AREA_TYPE,
    )
    # maps have no version route
    include_document_type(
        app,
        'maps',
        (topo_map.list_topo_maps, topo_map.get_topo_map),
        get_info=topo_map.get_topo_map_info,
        doc_type=MAP_TYPE,
    )
    # the image proxy (/images/proxy/{id}) and /images/list stay on Pyramid
    include_document_type(
        app,
        'images',
        (image.list_images, image.get_image),
        image.get_image_version,
        image.get_image_info,
        get_preview=image.get_image_preview,
        doc_type=IMAGE_TYPE,
        listing_parameters=[
            {
                'name': image.HOME_PARAM,
                'in': 'query',
                'required': False,
                'description': '`true`: the images of the home page, without '
                'those of the user profiles. Without search parameters only.',
                'schema': {'type': 'boolean'},
            }
        ],
    )
    # the personal fields of an xreport are for its author and the moderators
    include_document_type(
        app,
        'xreports',
        (xreport.list_xreports, xreport.get_xreport),
        xreport.get_xreport_version,
        xreport.get_xreport_info,
        doc_type=XREPORT_TYPE,
    )
    include_document_type(
        app,
        'outings',
        (outing.list_outings, outing.get_outing),
        outing.get_outing_version,
        outing.get_outing_info,
        get_preview=outing.get_outing_preview,
        doc_type=OUTING_TYPE,
    )
    # /reachableroutes and /routes/update_public_transportation_rating stay on
    # Pyramid
    include_document_type(
        app,
        'routes',
        (route.list_routes, route.get_route),
        route.get_route_version,
        route.get_route_info,
        get_preview=route.get_route_preview,
        doc_type=ROUTE_TYPE,
    )
    # /reachablewaypoints, /waypoints/{id}/stopareas, /waypoints/{id}/isReachable
    # and /waypoints_stopareas/... stay on Pyramid
    include_document_type(
        app,
        'waypoints',
        (waypoint.list_waypoints, waypoint.get_waypoint),
        waypoint.get_waypoint_version,
        waypoint.get_waypoint_info,
        get_preview=waypoint.get_waypoint_preview,
        doc_type=WAYPOINT_TYPE,
    )
    # the listing of the profiles is for the authenticated users, and a private
    # profile shows only the user name to the others; no version route
    include_document_type(
        app,
        'profiles',
        (user_profile.list_user_profiles, user_profile.get_user_profile),
        get_info=user_profile.get_user_profile_info,
        listing_permission='authenticated',
        doc_type=USERPROFILE_TYPE,
    )
    # the ratings of all the routes, recomputed (for the moderators)
    from c2corg_api.views.route import update_public_transportation_ratings

    include_handler_write(
        app,
        '/routes/update_public_transportation_rating',
        'POST',
        update_public_transportation_ratings,
        *handler_arguments(update_public_transportation_ratings),
        tag=tags.PUBLIC_TRANSPORT,
        summary='Recompute the public transport ratings of the routes',
    )
    # the writes, served by the functions of the views
    include_document_writes(app, 'books', book.create_book, book.update_book)
    include_document_writes(
        app, 'articles', article.create_article, article.update_article
    )
    include_document_writes(app, 'areas', area.create_area, area.update_area)
    include_document_writes(
        app, 'maps', topo_map.create_topo_map, topo_map.update_topo_map
    )
    include_document_writes(
        app, 'xreports', xreport.create_xreport, xreport.update_xreport
    )
    # the image proxy and /images/list (POST) stay on Pyramid
    include_document_writes(app, 'images', image.create_image, image.update_image)
    # a profile is created with its user: no creation route
    include_document_writes(app, 'profiles', None, user_profile.update_user_profile)
    include_document_writes(app, 'outings', outing.create_outing, outing.update_outing)
    include_document_writes(app, 'routes', route.create_route, route.update_route)
    include_document_writes(
        app, 'waypoints', waypoint.create_waypoint, waypoint.update_waypoint
    )
