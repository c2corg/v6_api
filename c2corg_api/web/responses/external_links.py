"""The answers of the external links routes (views.external_links)."""

import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel


class Reviewer(Inline):
    user_id: int = None
    # null: a user removed since
    name: str | None = None
    forum_username: str | None = None
    moderator: bool = None


class LinkArchive(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The archived copy proposed for a link whose page is gone (Wayback '
                'Machine), and the decision of a moderator; null: never looked up.'
            ),
            'type': ['object', 'null'],
        }
    )

    url: str | None = Field(
        None,
        description='https://web.archive.org/web/<14 digits>/<address>; null: '
        'no copy found.',
    )
    captured_at: datetime.datetime | None = None
    title: str | None = None
    doubts: list[Literal['file', 'soft_404', 'parked', 'title_changed', 'home']] = (
        Field(None, description='What to look at before using it.')
    )
    looked_up_at: datetime.datetime | None = None
    review: Literal['validated', 'refused'] | None = None
    reviewed_at: datetime.datetime | None = None
    reviewed_by: Reviewer | None = None


class ArchiveDecision(ResponseModel):
    url: str
    archive: LinkArchive
    documents: list[int] = Field(
        description='The documents changed (a new version each).'
    )
    skipped: list[JsonObject] = Field(
        description='The texts (document_id, lang) or fields (document_id, '
        'field) where the address is written otherwise: to change by hand.'
    )
