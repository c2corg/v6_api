"""The answers of the document reads, listings, versions and info."""
# Partly: the fields of a document depend on its type (and the activities of
# a route or an outing), only the fields of every document are described, the
# others are left open.

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel, uri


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


class InfoLocale(Inline):
    lang: str
    title: str = Field(description='The title, the name of the user for a profile.')
    title_prefix: str | None = Field(
        description='The prefix of the title of a route (the name of its main '
        'waypoint), `null` for the other types.'
    )


class DocumentInfo(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The title of a document in a language, for its URL: `document_id` '
                'and `locales`; or, for a redirected document, `redirects_to` and '
                '`available_langs`.'
            ),
        }
    )

    document_id: int = None
    locales: list[InfoLocale] = Field(
        None,
        description='One locale: in the language asked, else in the best other one.',
    )
    redirects_to: int = Field(
        None, description='The document this one was merged into.'
    )
    available_langs: list[str] = Field(
        None, description='The languages of the document it redirects to.'
    )


class PreviewImage(Inline):
    """The image of a preview."""

    model_config = ConfigDict(json_schema_extra={'type': ['object', 'null']})

    document_id: int
    filename: str
    width: int | None = Field(description='The width of the original image.')
    height: int | None = Field(description='The height of the original image.')


class DocumentPreview(Document):
    """What a popup shows of a document, or the document it redirects to."""

    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'What a popup shows of a document: its fields of the listings, '
                'which depend on its type, with one locale (its `summary` has '
                'about 300 characters at most, without links) and one image; '
                'or, for a redirected document, `redirects_to` and '
                '`available_langs`.'
            ),
        }
    )

    image: PreviewImage = Field(
        None,
        description='The associated image of the best quality, the most recent of '
        'them; `null` without image. For an image, itself.',
    )
    redirects_to: int = Field(
        None, description='The document this one was merged into.'
    )
