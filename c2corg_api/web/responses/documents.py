"""The answers of the document reads, listings and versions."""
# Partly: the fields of a document depend on its type (and the activities of
# a route or an outing), only the fields of every document are described, the
# others are left open.

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import JsonObject, ResponseModel, uri


class License(ResponseModel):
    """The licence of the document, `null` for a topo map."""

    model_config = ConfigDict(json_schema_extra={'type': ['object', 'null']})

    id: str = Field(
        description='An SPDX id (`CC-BY-SA-3.0`, `CC-BY-NC-ND-3.0`), or '
        '`copyright` for an image with all rights reserved.'
    )
    url: str = uri('The licence.')
    attribution_url: str = uri(
        'The history page of the document, which lists its contributors: the '
        'attribution the licence asks for.',
        required=False,
    )


class Document(ResponseModel):
    """A document: the other fields depend on its type."""

    model_config = ConfigDict(extra='allow')

    document_id: int = None
    version: int = None
    type: str = Field(None, description='The document type, e.g. `r`.')
    available_langs: list[str] | None = None
    license: License = None


class Documents(ResponseModel):
    documents: list[Document]
    total: int


class Version(ResponseModel):
    document: Document | None = Field(
        None, description='The document of the version, `null` if masked.'
    )
    version: JsonObject = None
    previous_version_id: int | None = None
    next_version_id: int | None = None
