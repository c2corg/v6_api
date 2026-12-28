"""The answers of the histories (web.history)."""
# As the views build them: views.document_history, views.document_changes,
# views.association_history.

import datetime

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel


class VersionInfo(ResponseModel):
    """A version of a document in a language: who wrote it, and when."""

    version_id: int
    user_id: int = Field(description='The author of the version.')
    name: str = Field(description='The name of the author.')
    moderator: bool = Field(description='The author is a moderator.')
    comment: str | None = Field(description='The comment of the change.')
    written_at: datetime.datetime
    masked: bool = Field(
        description='Hidden by a moderator: the document of the version is not '
        'shown (`GET /{type}/{id}/{lang}/{version_id}`).'
    )


class DocumentHistory(ResponseModel):
    """The versions of a document in a language, oldest first."""

    title: str = Field(description='The title of the document in this language.')
    versions: list[VersionInfo]


class ChangedDocument(Inline):
    document_id: int
    type: str = Field(description='The document type, e.g. `r`.')
    version: int = Field(
        description='The current version of the document (not that of the change).'
    )
    title: str = Field(description='The title of the version, in its language.')
    quality: str


class ChangeAuthor(Inline):
    user_id: int
    name: str
    username: str
    lang: str = Field(description='The language of the user.')
    moderator: bool


class DocumentChange(ResponseModel):
    """A new version of a document in a language."""

    written_at: datetime.datetime
    lang: str = Field(description='The language of the version.')
    version_id: int
    comment: str | None = Field(description='The comment of the change.')
    document: ChangedDocument
    user: ChangeAuthor


class DocumentChanges(ResponseModel):
    """The last changes of the documents but outings and profiles, newest first."""

    feed: list[DocumentChange]
    pagination_token: str = Field(
        None,
        description='The `token` of the next page: absent when the page is '
        'empty, the end of the changes.',
    )


class AssociatedLocale(Inline):
    lang: str
    title: str


class AssociatedDocument(Inline):
    document_id: int
    type: str = Field(description='The document type, e.g. `r`.')
    locales: list[AssociatedLocale] = Field(
        description='The title of the document in each of its languages.'
    )
    name: str = Field(None, description='The name of the user, for a profile.')


class AssociationUser(Inline):
    user_id: int
    name: str
    forum_username: str
    robot: bool
    moderator: bool
    blocked: bool


class AssociationChange(ResponseModel):
    """An association created or removed between two documents."""

    written_at: datetime.datetime
    is_creation: bool = Field(
        description='`true`: the association was created, `false`: removed.'
    )
    user: AssociationUser = Field(description='Who changed it.')
    parent_document: AssociatedDocument
    child_document: AssociatedDocument


class AssociationsHistory(ResponseModel):
    """The last changes of the associations, newest first."""

    count: int = Field(description='All the changes, for the pagination.')
    associations: list[AssociationChange]
