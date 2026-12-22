"""The histories: of a document, of the document changes, of the associations."""
# The routes call the functions of views/ through web.handlers, as the
# document routes do (#2365). Their parameters are typed
# (#2512).

from typing import Annotated

from fastapi import Depends, Query, Request

from c2corg_api.models.common.attributes import default_langs, quality_types
from c2corg_api.models.common.document_types import ALL as ALL_TYPES
from c2corg_api.models.common.document_types import USERPROFILE_TYPE
from c2corg_api.views.association_history import (
    LIMIT_DEFAULT,
    LIMIT_MAX,
    read_association_history,
)
from c2corg_api.views.document_changes import (
    DEFAULT_EXCLUDED_TYPES,
    read_document_changes,
)
from c2corg_api.views.document_history import read_document_history
from c2corg_api.views.feed import MAX_PAGE_LIMIT
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.handlers import serve_read, typed_values
from c2corg_api.web.params import (
    ChangesToken,
    DocumentId,
    Limit,
    Offset,
    PathLang,
    comma_list,
    integer,
    quality_range,
)
from c2corg_api.web.responses.history import (
    AssociationsHistory,
    DocumentChanges,
    DocumentHistory,
)

User = Annotated[CurrentUser | None, Depends(current_user)]
UserFilter = Annotated[
    integer('u') | None, Query(description='Only the changes of this user (id).')
]

# the profiles change with the accounts: not in the document changes
CHANGES_TYPES = [t for t in ALL_TYPES if t != USERPROFILE_TYPE]


def _codes(values):
    return ', '.join(f'`{v}`' for v in values)


def include(app):
    """Add the routes of this module to the FastAPI application."""
    methods = ['GET', 'HEAD']
    # a numeric id only, as the document routes (see web.documents)
    app.add_api_route(
        '/document/{id:int}/history/{lang}',
        document_history,
        methods=methods,
        operation_id='get_document_history',
        summary='List the versions of a document in a language',
        tags=[tags.ASSOCIATIONS_AND_HISTORY],
    )
    app.add_api_route(
        '/documents/changes',
        document_changes,
        methods=methods,
        operation_id='list_document_changes',
        summary='List the latest changes of the documents',
        tags=[tags.ASSOCIATIONS_AND_HISTORY],
    )
    app.add_api_route(
        '/associations-history',
        associations_history,
        methods=methods,
        operation_id='list_association_changes',
        summary='List the latest changes of the associations',
        tags=[tags.ASSOCIATIONS_AND_HISTORY],
    )


def document_history(request: Request, user: User, id: DocumentId, lang: PathLang):
    """Return the versions of a document in a language."""
    validated = {'id': id, 'lang': lang}
    return serve_read(request, user, [typed_values(validated)], read_document_history)


def document_changes(
    request: Request,
    user: User,
    limit: Annotated[
        Limit | None,
        Query(
            description=f'How many changes: 30 by default, {MAX_PAGE_LIMIT} at most.'
        ),
    ] = None,
    token: Annotated[
        ChangesToken | None,
        Query(description='The `pagination_token` of the previous page.'),
    ] = None,
    u: UserFilter = None,
    t: Annotated[
        comma_list('t', CHANGES_TYPES) | None,
        Query(
            description='Only the changes of documents of these types, comma '
            f'separated (e.g. `r,w`), among {_codes(CHANGES_TYPES)}. All types '
            f'but {_codes(DEFAULT_EXCLUDED_TYPES)} by default.',
        ),
    ] = None,
    langs: Annotated[
        comma_list('l', default_langs) | None,
        Query(
            alias='l',
            description='Only the changes of the locales in these languages, '
            'comma separated (e.g. `de,it`). A change of the fields every '
            'language shares (figures, geometry...) is a change of each locale.',
        ),
    ] = None,
    qa: Annotated[
        quality_range('qa') | None,
        Query(
            description='Only the changes of documents of these qualities now, '
            'from a quality to another, as the document lists (e.g. '
            '`medium,great`; `fine` for `fine` or better), among '
            f'{_codes(quality_types)}.',
        ),
    ] = None,
):
    """Return the last changes of the documents, filtered by user, type, language..."""
    # outings and profiles are left out unless asked for (outings only)
    validated = {
        'limit': limit,
        'token_id': token,
        'u': u,
        't': t,
        'l': langs,
        'qa': qa,
    }
    return serve_read(request, user, [typed_values(validated)], read_document_changes)


def associations_history(
    request: Request,
    user: User,
    d: Annotated[
        integer('d') | None,
        Query(description='Only the associations of this document (id).'),
    ] = None,
    offset: Annotated[
        Offset | None, Query(description='The first change, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None,
        Query(
            description=f'How many changes: {LIMIT_DEFAULT} by default, '
            f'{LIMIT_MAX} at most.'
        ),
    ] = None,
    u: UserFilter = None,
):
    """Return the last changes of the associations, of a document or a user."""
    validated = {'d': d, 'offset': offset, 'limit': limit, 'u': u}
    return serve_read(
        request, user, [typed_values(validated)], read_association_history
    )


for endpoint in (document_history, document_changes, associations_history):
    # described in the OpenAPI document (see web.openapi)
    endpoint.described = True
# their answers (web.responses)
document_history.response_schema = DocumentHistory
document_changes.response_schema = DocumentChanges
associations_history.response_schema = AssociationsHistory
