"""The videos of YouTube, Vimeo and Dailymotion linked by the texts.

A video shows in a text as a link with its credit (title, author, site,
duration) and a button that plays it here, on a click only: nothing is asked
of the site of the video while a page is read, for the privacy of the readers,
and a video of somebody else does not look like content of the site, under its
licence. What the site of a video says of it comes from its oEmbed answer (the
API of Dailymotion for Dailymotion: its oEmbed gives no duration), asked by
the scheduler (models.video_check.VideoCheck), a few videos every 10 minutes,
again within 30 days; never while a page is served.

Unlike the link checker, all the texts count, the personal ones too (outings
...): their videos show the same way.
"""

import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import case, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from c2corg_api.linkcheck.checker import NEVER_CHECKED, network_ok
from c2corg_api.linkcheck.fetch import fetch
from c2corg_api.markdown.video import (
    DAILYMOTION,
    HOSTS_RE,
    VIMEO,
    YOUTUBE,
    VideoRef,
    canonical,
    parse,
)
from c2corg_api.models.document import Document
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.video_check import GONE, OK, RESTRICTED, UNCHECKED, VideoCheck

log = logging.getLogger(__name__)

# videos asked per run (every 10 min): 20 is about 6,000 videos in 2 days
REQUESTS_PER_RUN = 20

# the site of the video asked again: an answer kept 30 days at most (the rule
# of YouTube), so 25 days ±20 %
OK_INTERVAL = timedelta(days=25)
# gone or restricted: asked again now and then (a video made public again)
NOT_PLAYABLE_INTERVAL = timedelta(days=30)
# no answer (timeout, 5xx, 429...): tomorrow
RETRY_INTERVAL = timedelta(days=1)
# what the site said, dropped when it could not be asked again for so long
KEEP_ANSWER = timedelta(days=30)
# a video no text links any more is forgotten (with what its site said)
FORGET_AFTER = timedelta(days=30)

# the length of video_checks.video_id: a longer id (made up) is not kept
MAX_VIDEO_ID = 100

# a key of pg_try_advisory_lock: one run at a time, whatever the processes
_LOCK_KEY = 0x76696465  # "vide"

# the system's random source (Bandit B311 on the random module)
_random = secrets.SystemRandom()


# the fields of the API of Dailymotion read
_DAILYMOTION_FIELDS = (
    'title,owner.screenname,owner.url,thumbnail_480_url,duration,'
    'allow_embed,private,status,aspect_ratio'
)

# a shape out of these bounds is not kept (a made-up answer): from a very
# tall video to a very wide one
MIN_ASPECT_RATIO = 0.2
MAX_ASPECT_RATIO = 5


# the video of a link as the texts store it (markdown.video.canonical): in
# SQL, to join the links (link_checks) and the videos (video_checks); the id
# ends the address or comes before its start (&t=, #t=, ?start=), so a longer
# id (a field written by hand, watch?v=<id>extra) is no video
_CANONICAL_ID_RE = {
    YOUTUBE: r'^https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})(?=$|&t=)',
    VIMEO: r'^https://vimeo\.com/([0-9]+(?:/[0-9a-f]{6,20})?)(?=$|#t=)',
    DAILYMOTION: r'^https://www\.dailymotion\.com/video/([A-Za-z0-9]+)(?=$|\?start=)',
}


def video_key_sql(url):
    """Return the (provider, video_id) of a link to a video in SQL, else NULLs."""
    # the addresses as written by the cooker only: an address left as written
    # (before #2978, until rebuild_text_references) has no video
    provider = case(
        *(
            (url.op('~')(pattern), provider)
            for provider, pattern in _CANONICAL_ID_RE.items()
        ),
        else_=None,
    )
    video_id = func.coalesce(
        *(func.substring(url, pattern) for pattern in _CANONICAL_ID_RE.values())
    )
    return provider, video_id


def info_url(provider, video_id):
    """Return the address of what the site says of a video (oEmbed, or API)."""
    ref = VideoRef(provider, video_id)
    if provider == YOUTUBE:
        return 'https://www.youtube.com/oembed?format=json&url=' + quote(
            canonical(ref), safe=''
        )
    if provider == VIMEO:
        return 'https://vimeo.com/api/oembed.json?width=640&url=' + quote(
            canonical(ref), safe=''
        )
    return (
        f'https://api.dailymotion.com/video/{quote(video_id, safe="")}'
        f'?fields={_DAILYMOTION_FIELDS}'
    )


def player_url(video_id):
    """Return the address of the player of Vimeo for a video (vimeo.com/ID[/hash])."""
    number, _, hash_ = video_id.partition('/')
    query = f'h={hash_}&dnt=1' if hash_ else 'dnt=1'
    return f'https://player.vimeo.com/video/{quote(number, safe="")}?{query}'


@dataclass
class Info:
    """What the site of a video said of it: its status and, when ok, its credit."""

    status: str
    title: str | None = None
    author_name: str | None = None
    author_url: str | None = None
    thumbnail_url: str | None = None
    duration: int | None = None
    aspect_ratio: float | None = None


def _text(value, length=300):
    if not isinstance(value, str):
        return None
    return ' '.join(value.split())[:length] or None


def _aspect_ratio(provider, data):
    """Return the width / height of a video its site gives, else None."""
    if provider == YOUTUBE:
        # its oEmbed gives a vertical video (a Short) the shape of a landscape one
        return None
    if provider == DAILYMOTION:
        ratio = data.get('aspect_ratio')
    else:
        # the size of the player of oEmbed (width=640): the shape of the video
        width, height = data.get('width'), data.get('height')
        if not all(isinstance(n, int) and n > 0 for n in (width, height)):
            return None
        ratio = width / height
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
        return None
    if not MIN_ASPECT_RATIO <= ratio <= MAX_ASPECT_RATIO:
        return None
    return round(ratio, 4)


def _web_url(value):
    if isinstance(value, str) and value.startswith(('https://', 'http://')):
        return value
    return None


def read_answer(provider, answer):
    """Return what an answer (fetch.Answer) says of a video (Info), None: nothing."""
    # None: no answer (timeout, 429, 5xx...), asked again tomorrow
    status = answer.http_status
    if answer.error or status is None:
        return None
    if status in (400, 404, 410):
        # 400: YouTube, for an id of no video
        return Info(GONE)
    if status in (401, 403):
        # private, or its author refuses the players of other sites
        return Info(RESTRICTED)
    if status != 200:
        return None
    try:
        data = json.loads(answer.text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if provider == DAILYMOTION:
        if data.get('status') in ('deleted', 'rejected'):
            return Info(GONE)
        if data.get('private') or data.get('allow_embed') is False:
            return Info(RESTRICTED)
        if data.get('status') not in (None, 'published'):
            # being uploaded, encoded...: not to be played yet
            return Info(RESTRICTED)
        names = {
            'title': 'title',
            'author_name': 'owner.screenname',
            'author_url': 'owner.url',
            'thumbnail_url': 'thumbnail_480_url',
        }
    else:
        names = {
            'title': 'title',
            'author_name': 'author_name',
            'author_url': 'author_url',
            'thumbnail_url': 'thumbnail_url',
        }
    duration = data.get('duration')
    return Info(
        OK,
        title=_text(data.get(names['title'])),
        author_name=_text(data.get(names['author_name'])),
        author_url=_web_url(data.get(names['author_url'])),
        thumbnail_url=_web_url(data.get(names['thumbnail_url'])),
        # not given by YouTube
        duration=duration if isinstance(duration, int) and duration > 0 else None,
        aspect_ratio=_aspect_ratio(provider, data),
    )


def _jitter(interval):
    """Spread the checks: ±20 %."""
    return interval * _random.uniform(0.8, 1.2)


def _forget_answer(video):
    video.title = None
    video.author_name = None
    video.author_url = None
    video.thumbnail_url = None
    video.duration = None
    video.aspect_ratio = None


def apply(video, info, answer, now):
    """Record what the site of a video said (Info, None: no answer)."""
    if answer is not None:
        video.http_status = answer.http_status
        video.error = answer.error
    if info is None:
        video.next_check_at = now + _jitter(RETRY_INTERVAL)
        if video.checked_at and now - video.checked_at > KEEP_ANSWER:
            # not asked again in time: what it said is not kept longer
            _forget_answer(video)
        return
    video.status = info.status
    video.checked_at = now
    if info.status == OK:
        video.title = info.title
        video.author_name = info.author_name
        video.author_url = info.author_url
        video.thumbnail_url = info.thumbnail_url
        video.duration = info.duration
        video.aspect_ratio = info.aspect_ratio
        video.next_check_at = now + _jitter(OK_INTERVAL)
    else:
        _forget_answer(video)
        video.next_check_at = now + _jitter(NOT_PLAYABLE_INTERVAL)


def check_video(video, now):
    """Ask the site of a video what it says of it; the number of requests made."""
    answer = fetch(info_url(video.provider, video.video_id))
    if video.provider == VIMEO and answer.http_status == 404:
        # the oEmbed of Vimeo answers 404 for a private video, or one its
        # author refuses the players of other sites, as for a deleted one;
        # its player tells them apart: 403 ("This video isn't available")
        # or 404
        player = fetch(player_url(video.video_id), read_body=False)
        # its status kept (403, 404...), the one that decided
        apply(video, read_player_answer(player), player, now)
        return 2
    apply(video, read_answer(video.provider, answer), answer, now)
    return 1


def read_player_answer(answer):
    """Return what the player of Vimeo says of a video oEmbed does not know."""
    if answer.error:
        return None
    if answer.http_status in (401, 403):
        return Info(RESTRICTED)
    if answer.http_status in (404, 410):
        return Info(GONE)
    # no answer, or a video it plays that oEmbed does not know: tomorrow
    return None


def sync_videos(session, now):
    """Add the videos newly linked by the texts, forget the old ones."""
    # (linked, forgotten). The documents shown only: not merged (a deleted
    # document has no locale any more, so no link).
    urls = session.execute(
        select(ExternalLink.url)
        .join(Document, Document.document_id == ExternalLink.document_id)
        .where(Document.redirects_to.is_(None))
        .where(ExternalLink.host.op('~')(HOSTS_RE))
        .distinct()
    ).scalars()
    refs = {
        (ref.provider, ref.video_id)
        for url in urls
        if (ref := parse(url)) and len(ref.video_id) <= MAX_VIDEO_ID
    }
    rows = [
        {
            'provider': provider,
            'video_id': video_id,
            'status': UNCHECKED,
            'next_check_at': NEVER_CHECKED,
            'last_seen_at': now,
        }
        for provider, video_id in sorted(refs)
    ]
    for i in range(0, len(rows), 1000):
        statement = insert(VideoCheck).values(rows[i : i + 1000])
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[VideoCheck.provider, VideoCheck.video_id],
                set_={'last_seen_at': statement.excluded.last_seen_at},
            )
        )
    forgotten = session.execute(
        delete(VideoCheck).where(VideoCheck.last_seen_at < now - FORGET_AFTER)
    ).rowcount
    return len(rows), forgotten


def expire_answers(session, now):
    """Forget what the sites said longer ago than KEEP_ANSWER; the number."""
    # also when the network is down or the video never comes due again
    return session.execute(
        update(VideoCheck)
        .where(VideoCheck.checked_at < now - KEEP_ANSWER)
        .where(
            or_(
                VideoCheck.title.is_not(None),
                VideoCheck.author_name.is_not(None),
                VideoCheck.author_url.is_not(None),
                VideoCheck.thumbnail_url.is_not(None),
                VideoCheck.duration.is_not(None),
                VideoCheck.aspect_ratio.is_not(None),
            )
        )
        .values(
            title=None,
            author_name=None,
            author_url=None,
            thumbnail_url=None,
            duration=None,
            aspect_ratio=None,
        )
    ).rowcount


def due_videos(session, now, limit):
    """Return the videos to ask about now, the most overdue first."""
    return (
        session.query(VideoCheck)
        .filter(VideoCheck.next_check_at <= now)
        .order_by(VideoCheck.next_check_at)
        .limit(limit)
        .all()
    )


def run(bind, requests_per_run=REQUESTS_PER_RUN, now=None):
    """Sync the videos, ask about the due ones; return the number of requests."""
    # one run at a time (as linkcheck.checker.run)
    with bind.connect().execution_options(isolation_level='AUTOCOMMIT') as lock:
        if not lock.execute(
            text('select pg_try_advisory_lock(:key)'), {'key': _LOCK_KEY}
        ).scalar():
            log.info('VideoCheck checker: another run is going on')
            return 0
        try:
            with Session(bind, expire_on_commit=False) as session:
                return run_in(session, requests_per_run, now)
        finally:
            lock.execute(text('select pg_advisory_unlock(:key)'), {'key': _LOCK_KEY})


def run_in(session, requests_per_run, now=None):
    """Sync the videos and ask about the due ones in a session (each committed)."""
    start = now or datetime.now(UTC)
    linked, forgotten = sync_videos(session, start)
    expired = expire_answers(session, start)
    session.commit()
    log.info(
        'VideoCheck checker: %d videos linked, %d forgotten, %d answers expired',
        linked,
        forgotten,
        expired,
    )
    if not network_ok():
        log.warning('VideoCheck checker: the network does not answer, no check')
        return 0
    requests = 0
    for video in due_videos(session, start, requests_per_run):
        if requests >= requests_per_run:
            # two requests for some videos of Vimeo
            break
        key = (video.provider, video.video_id)
        if requests:
            # one request per second
            time.sleep(1)
        try:
            # no transaction open during the request
            session.commit()
            requests += check_video(video, now or datetime.now(UTC))
            session.commit()
        except Exception:
            # one odd answer must not stop the runs: it waits, the others go on
            log.exception('VideoCheck checker: asking about %s %s failed', *key)
            session.rollback()
            odd = session.get(VideoCheck, key)
            if odd is not None:
                odd.next_check_at = (now or datetime.now(UTC)) + RETRY_INTERVAL
                session.commit()
    log.info('VideoCheck checker: %d requests', requests)
    return requests
