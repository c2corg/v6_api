"""The answer of the videos (web.videos)."""

from typing import Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, RawAnswer, ResponseModel


class Video(Inline):
    provider: Literal['youtube', 'vimeo', 'dailymotion']
    video_id: str = Field(
        description='The id on its site; for an unlisted video of Vimeo, with its '
        'hash (`123456/abcdef`).'
    )
    status: Literal['unchecked', 'ok', 'gone', 'restricted'] = Field(
        description='What its site said: `ok` (it plays), `gone` (removed), '
        '`restricted` (private, or not playable on other sites), `unchecked` '
        '(not asked yet).'
    )
    title: str | None = Field(None, description='`ok` only.')
    author_name: str | None = Field(None, description='`ok` only.')
    author_url: str | None = Field(
        None, description='The page of the author on the site of the video.'
    )
    duration: int | None = Field(
        None,
        description='In seconds; `null` for YouTube (its oEmbed does not give it).',
    )
    aspect_ratio: float | None = Field(
        None,
        description='Its width / its height (`0.5625`: vertical, 9:16), to size '
        'the thumbnail and the player before it plays; `null` for YouTube (its '
        'oEmbed does not give it right).',
    )


class Videos(ResponseModel):
    """What the sites of the videos said of them, as the server last asked.

    Read from the database only (the videos are checked in the background,
    linkcheck.video): no request is sent to YouTube, Vimeo or Dailymotion while
    a page is read. The videos the server does not know are left out.
    """

    videos: list[Video]


VIDEO_THUMBNAIL = RawAnswer(
    description='The thumbnail of the video, as its site serves it (JPEG, PNG '
    'or WebP), passed on by the API. 404: a video unknown, not checked yet, '
    'removed or private; 403: shown by a page of another site; 502: its site '
    'did not give it; 503: too many thumbnails asked at once, ask again later '
    '(Retry-After).',
    media_type='image/jpeg',
    schema={'type': 'string', 'format': 'binary'},
    headers={
        'Cache-Control': {
            'description': 'Kept a day by the browsers.',
            'schema': {'type': 'string'},
        },
    },
)
