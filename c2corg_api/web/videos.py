"""The credit of the videos linked by the texts (title, author, duration).

The texts cook a link to a video of YouTube, Vimeo or Dailymotion as
<a c2c:role="video" c2c:provider c2c:video-id> (markdown.video): the client
asks here what the site of each video says of it, to show its credit and its
duration next to the link, and plays it only on a click. What is answered was
asked by the server in the background (linkcheck.video, models.video_check):
reading a page sends nothing to the sites of the videos, for the privacy of
the readers.

Apart from the cooked text: the cooked text is cached until the next
deployment, the credit changes on its own (a video checked again, removed; the
data of YouTube is refreshed or forgotten within 30 days).
"""

import re
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Query, Response
from sqlalchemy import select, tuple_

from c2corg_api.linkcheck.fetch import fetch
from c2corg_api.models.video_check import OK, VideoCheck
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.responses.videos import VIDEO_THUMBNAIL, Videos

# the videos of a page asked at once
MAX_VIDEOS = 100
# an hour in a browser or a proxy: a video checked again shows within the hour
CACHE_CONTROL = 'public, max-age=3600'
# a thumbnail: a day in the browser (nothing is stored by the server)
THUMBNAIL_CACHE_CONTROL = 'public, max-age=86400'
# a reader waits for it
THUMBNAIL_TIMEOUT = 5
# where the sites of the videos serve their thumbnails (what their oEmbed
# gives): the thumbnail is only asked there
_THUMBNAIL_HOSTS = re.compile(
    r'^(i[0-9]?\.ytimg\.com|i\.vimeocdn\.com|s[0-9]*\.dmcdn\.net)$'
)
_THUMBNAIL_TYPES = ('image/jpeg', 'image/png', 'image/webp')

# the ids as the texts give them (markdown.video): anything else is not asked
_VIDEO_ID_RE = {
    'youtube': re.compile(r'^[A-Za-z0-9_-]{11}$'),
    'vimeo': re.compile(r'^[0-9]+(/[0-9a-f]{6,20})?$'),
    'dailymotion': re.compile(r'^[A-Za-z0-9]+$'),
}

Ids = Annotated[
    str,
    Query(
        description='The videos, `provider:id` separated by commas '
        f'(`youtube:aqz-KE-bpKQ,vimeo:76979871`), at most {MAX_VIDEOS}; '
        'the ids that are not ids of their site are left out.'
    ),
]


Id = Annotated[
    str,
    Query(description='The video, `provider:id` (`youtube:aqz-KE-bpKQ`).'),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    # described in the OpenAPI document (see web.openapi)
    videos.described = True
    thumbnail.described = True
    app.add_api_route(
        '/videos',
        videos,
        methods=['GET', 'HEAD'],
        operation_id=videos.__name__,
        summary='Get the credit of videos (title, author, duration)',
        tags=[tags.DOCUMENTS],
    )
    app.add_api_route(
        '/videos/thumbnail',
        thumbnail,
        methods=['GET'],
        operation_id=thumbnail.__name__,
        summary='Get the thumbnail of a video, through the API',
        tags=[tags.DOCUMENTS],
    )


def parse_ids(value):
    """Return the (provider, id) of `provider:id,...`, valid ones, each once."""
    keys = []
    for item in value.split(','):
        provider, _, video_id = item.strip().partition(':')
        pattern = _VIDEO_ID_RE.get(provider)
        if pattern and pattern.match(video_id) and (provider, video_id) not in keys:
            keys.append((provider, video_id))
    return keys


def videos(response: Response, ids: Ids):
    """Return what the sites of these videos said of them."""
    keys = parse_ids(ids)
    if len(keys) > MAX_VIDEOS:
        return error_response([('querystring', 'ids', f'at most {MAX_VIDEOS} videos')])
    by_key = {}
    if keys:
        # read within the session: closed, its rows are expired and detached
        with request_session() as session:
            by_key = {
                (video.provider, video.video_id): _video(video)
                for video in session.scalars(
                    select(VideoCheck).where(
                        tuple_(VideoCheck.provider, VideoCheck.video_id).in_(keys)
                    )
                )
            }
    response.headers['Cache-Control'] = CACHE_CONTROL
    # the CORS headers depend on the Origin (web.cors): a copy kept for a
    # request without one must not answer a cross-origin one
    response.headers['Vary'] = 'Origin'
    return {'videos': [by_key[key] for key in keys if key in by_key]}


def _video(video):
    playable = video.status == OK
    return {
        'provider': video.provider,
        'video_id': video.video_id,
        'status': video.status,
        # the credit of a video that plays only (a video gone keeps none)
        'title': video.title if playable else None,
        'author_name': video.author_name if playable else None,
        'author_url': video.author_url if playable else None,
        'duration': video.duration if playable else None,
    }


def thumbnail(id: Id):
    """Return the thumbnail of a video, as its site serves it."""
    # Through the API: a reader's browser asks nothing of the site of the
    # video before a click (its address, its cookies). Passed on as it is (the
    # rules of YouTube: not altered), not stored; only for a video that plays,
    # from the address its site gave (linkcheck.video), on its image servers.
    keys = parse_ids(id)
    if len(keys) != 1:
        return error_response([('querystring', 'id', 'not a video')])
    with request_session() as session:
        video = session.get(VideoCheck, keys[0])
    address = video.thumbnail_url if video and video.status == OK else None
    if not address or not _thumbnail_host(address):
        return Response(status_code=404)
    answer = fetch(address, image=True, timeout=THUMBNAIL_TIMEOUT)
    content_type = answer.content_type.split(';')[0].strip().lower()
    if (
        answer.http_status != 200
        or not answer.body
        or (content_type not in _THUMBNAIL_TYPES)
    ):
        return Response(status_code=502)
    return Response(
        content=answer.body,
        media_type=content_type,
        headers={
            'Cache-Control': THUMBNAIL_CACHE_CONTROL,
            'X-Content-Type-Options': 'nosniff',
        },
    )


def _thumbnail_host(address):
    try:
        parts = urlsplit(address)
    except ValueError:
        return False
    return parts.scheme == 'https' and bool(
        _THUMBNAIL_HOSTS.match((parts.hostname or '').lower())
    )


# the answer, for the OpenAPI document (web.responses)
videos.response_schema = Videos
# the image itself
thumbnail.raw_answer = VIDEO_THUMBNAIL
