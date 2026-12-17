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

from fastapi import Query, Response
from sqlalchemy import select, tuple_

from c2corg_api.models.video_check import OK, VideoCheck
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.responses.videos import Videos

# the videos of a page asked at once
MAX_VIDEOS = 100
# an hour in a browser or a proxy: a video checked again shows within the hour
CACHE_CONTROL = 'public, max-age=3600'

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


def include(app):
    """Add the route of this module to the FastAPI application."""
    # described in the OpenAPI document (see web.openapi)
    videos.described = True
    app.add_api_route(
        '/videos',
        videos,
        methods=['GET', 'HEAD'],
        operation_id=videos.__name__,
        summary='Get the credit of videos (title, author, duration)',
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


# the answer, for the OpenAPI document (web.responses)
videos.response_schema = Videos
