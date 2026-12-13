"""The answers of the feeds (web.feeds)."""
# As views.feed.load_feed builds them, for the three feeds.

import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from c2corg_api.models.common.attributes import feed_change_types
from c2corg_api.web.responses import ResponseModel
from c2corg_api.web.responses.documents import Document

FeedChangeType = Literal[tuple(feed_change_types)]


class FeedChange(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'A change of the feed: a document created or updated, or photos '
                'added. The documents are written as the listings write them '
                '(the users as their profile): a change whose document or author '
                'can no longer be read is left out.'
            ),
        }
    )

    id: int = Field(description='The id of the change.')
    time: datetime.datetime = Field(description='When the change was made.')
    user: Document = Field(description='The profile of the author of the change.')
    participants: list[Document] = Field(
        description='The profiles of the other users of the change (the '
        'participants of an outing).'
    )
    change_type: FeedChangeType
    document: Document = Field(description='The document changed.')
    image1: Document | None = Field(description='An image of the change.')
    image2: Document | None = Field(description='An image of the change.')
    image3: Document | None = Field(description='An image of the change.')
    more_images: bool = Field(description='The change has more than three images.')


class Feed(ResponseModel):
    """The changes of a feed, newest first."""

    feed: list[FeedChange]
    pagination_token: str = Field(
        None,
        description='The `token` of the next page: absent at the end of the '
        'feed. A page can hold fewer changes than `limit`, or none, before '
        'the end: the changes whose document or author can no longer be read '
        'are left out.',
    )
