"""The answers of the favourites and of their folders (web.favourites)."""
# As views.favourite builds them; /tags/... are their former routes.

import datetime

from pydantic import Field

from c2corg_api.web.responses import ResponseModel


class FavouriteFolder(ResponseModel):
    """A favourite folder of the user."""

    id: int
    name: str
    position: int = Field(description='The order of the folder, from 0.')
    created_at: datetime.datetime


class Favourite(ResponseModel):
    """A favourite document, with its title in the language asked, else the best."""

    document_id: int
    type: str = Field(description='The document type, e.g. `r`.')
    folder_id: int | None = Field(
        description='The folder of the favourite, `null` for the main list.'
    )
    created_at: datetime.datetime = Field(description='When it became a favourite.')
    lang: str | None = Field(
        description='The language of the title, `null` if the document has no locale.'
    )
    title: str | None
    title_prefix: str | None = Field(
        description='The prefix of the title of a route (its main waypoint), '
        '`null` for the other types and a route without one.'
    )


class FavouriteFolders(ResponseModel):
    """The favourite folders of the user, in their order."""

    folders: list[FavouriteFolder]


class Favourites(ResponseModel):
    """The favourites of the user, latest first, and their folders, in their order."""

    favourites: list[Favourite]
    folders: list[FavouriteFolder]


class FavouriteState(ResponseModel):
    """Whether the document is a favourite of the user, and in which folder."""

    favourite: bool
    folder_id: int | None = Field(
        description='The folder of the favourite, `null` for the main list or '
        'when the document is not a favourite.'
    )


class TodoTag(ResponseModel):
    """Whether the user has the document in favourites (formerly, tagged as todo)."""

    todo: bool
