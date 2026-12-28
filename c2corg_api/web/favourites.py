"""The routes of the favourites of the users and of their folders."""
# The routes call the functions of views/favourite.py through web.handlers,
# as the other routes of the users do; /tags/... are their former routes
# (web.misc, web.user_actions).

from typing import Annotated

from fastapi import Depends, Path, Query, Request

from c2corg_api.views.favourite import (
    add_favourite,
    create_folder,
    delete_folder,
    move_favourite,
    order_folders,
    read_favourite,
    read_favourites,
    read_folders,
    remove_favourite,
    rename_folder,
)
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.checks import permission_check
from c2corg_api.web.documents import handler_arguments, include_handler_write
from c2corg_api.web.handlers import serve_read, typed_values
from c2corg_api.web.params import Lang, natural
from c2corg_api.web.responses.favourites import (
    FavouriteFolders,
    Favourites,
    FavouriteState,
)

User = Annotated[CurrentUser | None, Depends(current_user)]

JSON = ['application/json']

# the writes: (path, HTTP method, function, summary), with the checks of the
# function's decorator (see web.documents.include_document_writes)
WRITES = [
    ('/favourites/add', 'POST', add_favourite, 'Add a document to your favourites'),
    (
        '/favourites/remove',
        'POST',
        remove_favourite,
        'Remove a document from your favourites',
    ),
    (
        '/favourites/move',
        'POST',
        move_favourite,
        'Move a favourite to a folder or the main list',
    ),
    ('/favourites/folders', 'POST', create_folder, 'Create a favourite folder'),
    (
        '/favourites/folders/order',
        'POST',
        order_folders,
        'Order your favourite folders',
    ),
    ('/favourites/folders/{id:int}', 'PUT', rename_folder, 'Rename a favourite folder'),
    (
        '/favourites/folders/{id:int}',
        'DELETE',
        delete_folder,
        'Delete a favourite folder',
    ),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    methods = ['GET', 'HEAD']
    # a numeric id only, as the document routes (see web.documents)
    for path, endpoint, summary in (
        ('/favourites', favourites, 'List your favourites and their folders'),
        ('/favourites/folders', folders, 'List your favourite folders'),
        (
            '/favourites/has/{document_id:int}',
            has_favourite,
            'Tell whether a document is in your favourites',
        ),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=methods,
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.FAVOURITES],
        )
    for path, http_method, function, summary in WRITES:
        include_handler_write(
            app,
            path,
            http_method,
            function,
            *handler_arguments(function),
            tag=tags.FAVOURITES,
            summary=summary,
        )


def _checks():
    # the content type and the permission are checked before the parameters,
    # as Cornice and Pyramid did
    check = permission_check('authenticated', JSON)
    return Annotated[None, Depends(check)]


def favourites(
    request: Request,
    user: User,
    _: _checks(),
    lang: Annotated[
        Lang | None,
        Query(
            alias='pl',
            description='The title of each document in this language if it '
            'exists, else in the best other one; the language of the user '
            'by default.',
        ),
    ] = None,
):
    """Return the favourites and the favourite folders of the authenticated user."""
    validated = {'lang': lang}
    return serve_read(request, user, [typed_values(validated)], read_favourites)


def folders(request: Request, user: User, _: _checks()):
    """Return the favourite folders of the authenticated user, in their order."""
    return serve_read(request, user, [], read_folders)


def has_favourite(
    request: Request,
    user: User,
    _: _checks(),
    document_id: Annotated[
        natural('document_id'), Path(description='The document id.')
    ],
):
    """Tell whether the authenticated user has a document in favourites."""
    validated = {'document_id': document_id}
    return serve_read(request, user, [typed_values(validated)], read_favourite)


for endpoint in (favourites, folders, has_favourite):
    # read by the route inventory of the contract tests (routes.txt)
    endpoint.permission = 'authenticated'
    # described in the OpenAPI document (see web.openapi)
    endpoint.described = True

# their answers, for the OpenAPI document (web.openapi.document_responses)
favourites.response_schema = Favourites
folders.response_schema = FavouriteFolders
has_favourite.response_schema = FavouriteState
