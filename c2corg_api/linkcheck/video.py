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
import re
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, quote, urlsplit

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from c2corg_api.linkcheck.checker import NEVER_CHECKED, network_ok
from c2corg_api.linkcheck.fetch import fetch
from c2corg_api.models.document import Document
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.video_check import GONE, OK, RESTRICTED, UNCHECKED, VideoCheck

log = logging.getLogger(__name__)

YOUTUBE = 'youtube'
VIMEO = 'vimeo'
DAILYMOTION = 'dailymotion'
PROVIDERS = (YOUTUBE, VIMEO, DAILYMOTION)

# the hosts of the videos, as external_links.host (lowercase, no port)
HOSTS_RE = (
    r'(^|\.)(youtube\.com|youtube-nocookie\.com|youtu\.be|vimeo\.com'
    r'|dailymotion\.com|dai\.ly)$'
)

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


@dataclass(frozen=True)
class VideoRef:
    """A video an address leads to, and where it starts (seconds, or None)."""

    provider: str
    # the id on its site; for an unlisted video of Vimeo, with its hash
    # (123456/abcdef)
    video_id: str
    start: int | None = None


_YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')
_YOUTUBE_PATH_RE = re.compile(r'^/(?:shorts|live|embed|v)/([^/?#]+)')
# vimeo.com/123, /123/abcdef (unlisted), /channels/x/123, /groups/x/videos/123,
# /album/1/video/123, /showcase/1/video/123; player.vimeo.com/video/123
_VIMEO_PATH_RE = re.compile(
    r'^/(?:video/)?'
    r'(?:(?:channels/[^/]+|groups/[^/]+/videos|album/\d+/video|showcase/\d+/video)/)?'
    r'(\d+)(?:/([0-9a-f]{6,20}))?/?$'
)
_VIMEO_HASH_RE = re.compile(r'^[0-9a-f]{6,20}$')
_DAILYMOTION_PATH_RE = re.compile(r'^/(?:embed/)?video/([A-Za-z0-9]+)')
_DAILYMOTION_SHORT_RE = re.compile(r'^/([A-Za-z0-9]+)/?$')
# 90, 90s, 1m30s, 1h2m3s, 01:30
_TIME_RE = re.compile(r'^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$')
_CLOCK_RE = re.compile(r'^(?:(\d+):)?(\d+):(\d+)$')


def _seconds(value):
    """Return a start time written as 90, 90s, 1m30s or 1:30 in seconds, or None."""
    value = (value or '').strip().lower()
    if not value:
        return None
    if match := _CLOCK_RE.match(value):
        hours, minutes, seconds = (int(g or 0) for g in match.groups())
    elif (match := _TIME_RE.match(value)) and any(match.groups()):
        hours, minutes, seconds = (int(g or 0) for g in match.groups())
    else:
        return None
    total = hours * 3600 + minutes * 60 + seconds
    return total or None


def _start(query, fragment, names):
    """Return the start time given by one of the parameters `names`, or None."""
    for name in names:
        if values := query.get(name):
            return _seconds(values[0])
    fragment_query = parse_qs(fragment)
    for name in names:
        if values := fragment_query.get(name):
            return _seconds(values[0])
    return None


def _host(parts):
    return (parts.hostname or '').lower().removeprefix('www.')


def parse(url):
    """Return the video an address leads to (VideoRef), or None."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ('http', 'https'):
        return None
    host = _host(parts)
    query = parse_qs(parts.query)
    if host == 'youtu.be':
        video_id = parts.path.strip('/').split('/')[0]
    elif host in ('youtube.com', 'youtube-nocookie.com') or host.endswith(
        '.youtube.com'
    ):
        if parts.path.rstrip('/') == '/watch':
            video_id = (query.get('v') or [''])[0]
        elif match := _YOUTUBE_PATH_RE.match(parts.path):
            video_id = match.group(1)
        else:
            return None
    elif host in ('vimeo.com', 'player.vimeo.com'):
        match = _VIMEO_PATH_RE.match(parts.path)
        if not match:
            return None
        video_id, private_hash = match.groups()
        private_hash = private_hash or (query.get('h') or [''])[0]
        if private_hash and _VIMEO_HASH_RE.match(private_hash):
            video_id = f'{video_id}/{private_hash}'
        start = _start(query, parts.fragment, ('t',))
        return VideoRef(VIMEO, video_id, start)
    elif host == 'dailymotion.com' or host.endswith('.dailymotion.com'):
        match = _DAILYMOTION_PATH_RE.match(parts.path)
        if not match:
            return None
        start = _start(query, parts.fragment, ('start',))
        return VideoRef(DAILYMOTION, match.group(1), start)
    elif host == 'dai.ly':
        match = _DAILYMOTION_SHORT_RE.match(parts.path)
        if not match:
            return None
        start = _start(query, parts.fragment, ('start',))
        return VideoRef(DAILYMOTION, match.group(1), start)
    else:
        return None
    if not _YOUTUBE_ID_RE.match(video_id):
        return None
    start = _start(query, parts.fragment, ('t', 'start', 'time_continue'))
    return VideoRef(YOUTUBE, video_id, start)


def canonical(ref):
    """Return the address of a video, without anything but where it starts."""
    # what the share buttons add (si=, feature=, utm_*, fbclid...) says who
    # shared it, from where: kept out of the links of the site
    if ref.provider == YOUTUBE:
        start = f'&t={ref.start}' if ref.start else ''
        return f'https://www.youtube.com/watch?v={ref.video_id}{start}'
    if ref.provider == VIMEO:
        start = f'#t={ref.start}s' if ref.start else ''
        return f'https://vimeo.com/{ref.video_id}{start}'
    start = f'?start={ref.start}' if ref.start else ''
    return f'https://www.dailymotion.com/video/{ref.video_id}{start}'


# the fields of the API of Dailymotion read
_DAILYMOTION_FIELDS = (
    'title,owner.screenname,owner.url,thumbnail_480_url,duration,'
    'allow_embed,private,status'
)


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


@dataclass
class Info:
    """What the site of a video said of it: its status and, when ok, its credit."""

    status: str
    title: str | None = None
    author_name: str | None = None
    author_url: str | None = None
    thumbnail_url: str | None = None
    duration: int | None = None


def _text(value, length=300):
    if not isinstance(value, str):
        return None
    return ' '.join(value.split())[:length] or None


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
        video.next_check_at = now + _jitter(OK_INTERVAL)
    else:
        _forget_answer(video)
        video.next_check_at = now + _jitter(NOT_PLAYABLE_INTERVAL)


def check_video(video, now):
    """Ask the site of a video what it says of it; the number of requests made."""
    answer = fetch(info_url(video.provider, video.video_id))
    apply(video, read_answer(video.provider, answer), answer, now)
    return 1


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
            )
        )
        .values(
            title=None,
            author_name=None,
            author_url=None,
            thumbnail_url=None,
            duration=None,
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
