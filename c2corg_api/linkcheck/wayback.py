"""Find an archived copy of a link whose page is gone (Wayback Machine).

For a link dead, failing for a month, parked, suspect, gone or taken over
(see due_lookups), the copy of the page the Wayback Machine of the Internet
Archive kept is proposed to the moderators, who open it and decide: the texts
then link the copy (views.external_links), or no copy is usable.

Which copy (see choose): the last one before the page was last seen fine
(last_ok_at); without that date, or for a domain taken over since (its last
copies may show the new owner), the first one after the link was added to
the document, when its writer saw the page. What the moderator should look
at is noted (doubts): a file (PDF...: not read), a title saying not found, a
parked domain, a title unlike the page's one, a copy that is the home page
of the site (the page was sent there).

Calmly: a few links per run of the checker, a pause between two requests,
and when the archive refuses (429, 5xx, offline), no more requests for a
while, longer at each refusal. A link without copy is looked up again after
months.

Never for a video (YouTube, Vimeo, Dailymotion: VIDEO_HOST): the archive keeps
no video that plays, and its address would only tell the archive what the texts
link.

The copies the texts link (chosen by a moderator, or written by a contributor)
are checked too, by the checker (checker.check_copies): only that the archive
still shows them (a capture of the same page, about the same time), never what
they show, which does not change. Again after COPY_INTERVAL when shown; a copy
the archive no longer shows (the owner of the site asked to exclude it...) is
dead after failing a few times, weeks apart, as any link: to fix by hand.
"""

import difflib
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit, urlunsplit

from sqlalchemy import and_, func, or_, select

from c2corg_api.linkcheck import classify as c
from c2corg_api.linkcheck import fetch as f
from c2corg_api.linkcheck import replace
from c2corg_api.linkcheck.fetch import fetch
from c2corg_api.models.document import ArchiveDocumentLocale
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import (
    DEAD,
    FAILING,
    GENUINE,
    GONE,
    PARKED,
    SUSPECT,
    TAKEN_OVER,
    LinkCheck,
    LinkHost,
)

log = logging.getLogger(__name__)

ARCHIVE_HOST = 'web.archive.org'
_CDX = 'https://web.archive.org/cdx/search/cdx'

# the address of a copy: https://web.archive.org/web/<14 digits>/<address>
COPY_RE = re.compile(r'^https?://web\.archive\.org/web/(\d{14})/(https?://.+)$')

# a copy the archive shows is checked again after (5 years): it does not change
COPY_INTERVAL = timedelta(days=5 * 365)
# a copy shown by the archive at another time than its address says (the
# archive sends to the closest capture it has): the same copy if that close
COPY_NEAR = timedelta(days=90)
# the copies checked per run of the checker (every 10 minutes): about 140 a day
COPY_CHECKS_PER_RUN = 1
# the error of a copy the archive shows at another time only
OTHER_CAPTURE = 'other_capture'
# the errors of a request to the archive that tell about the archive (down,
# unreachable...), not about the address asked: the archive waits
_ARCHIVE_ERRORS = {
    f.DNS,
    f.DNS_TEMPORARY,
    f.REFUSED,
    f.TLS,
    f.TLS_CHAIN,
    f.TIMEOUT,
    f.CONNECTION,
}
# the path of a copy: /web/<timestamp>[id_, im_...]/<address>, the timestamp
# whole (14 digits), shortened (2019) or * (any time)
_COPY_PATH_RE = re.compile(r'^/web/(\d{1,14}|\*)(?:[a-z]{2}_)?/(https?:/.+)$')

# links looked up per run of the checker (every 10 minutes): about 400 a day
LOOKUPS_PER_RUN = 3
# between two requests to the archive (well under its limits, about 24 a
# minute for the searches)
PAUSE = 5
# a link failing that long is looked up (a dead one at once)
FAILING_FOR = timedelta(days=30)
# a link without copy is looked up again after
NO_COPY_AGAIN = timedelta(days=180)
# after a refusal of the archive, no request for that long, doubled at each
# new refusal
REFUSED_WAIT = timedelta(hours=1)
REFUSED_WAIT_MAX = timedelta(days=2)

# the sites of videos (the link, or the page it goes to): never looked up
_VIDEO_SITES = (
    r'(youtube\.com|youtube-nocookie\.com|youtu\.be'
    r'|vimeo\.com|dailymotion\.com|dai\.ly)'
)
VIDEO_HOST = rf'(^|\.){_VIDEO_SITES}$'
# the same, as the host of an address
_VIDEO_URL = rf'^https?://([^/?#@]*@)?([^/?#:]*\.)?{_VIDEO_SITES}\.?(:[0-9]+)?([/?#]|$)'

# what a moderator should look at in a copy
DOUBT_FILE = 'file'
DOUBT_NOT_FOUND = 'soft_404'
DOUBT_PARKED = 'parked'
DOUBT_TITLE = 'title_changed'
DOUBT_HOME = 'home'

# a copy whose text is that close to the home page of the site is the home page
_HOME_SIMILARITY = 0.9
# the first words of the title of a home page
_HOME_WORDS = {'home', 'homepage', 'accueil', 'startseite', 'inicio', 'inizio'}


class Refused(Exception):
    """The archive did not answer as expected: no more requests for a while."""


def copy_address(timestamp, url):
    """Return the address of a copy of a page (the archive shows it, its frame)."""
    return f'https://{ARCHIVE_HOST}/web/{timestamp}/{url}'


def copy_time(timestamp):
    """Return when a copy was captured, from its 14 digits."""
    return datetime.strptime(timestamp, '%Y%m%d%H%M%S').replace(tzinfo=UTC)


def copy_parts(url):
    """Return (timestamp, address) of a copy of the archive, else None."""
    # the host in any case, the default port written or not; the timestamp
    # None when not whole (a shortened one, *); the address with its query
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return None
    if (parts.hostname or '').rstrip('.') != ARCHIVE_HOST or port not in (
        None,
        80,
        443,
    ):
        return None
    path = parts.path + (f'?{parts.query}' if parts.query else '')
    match = _COPY_PATH_RE.match(path)
    if match is None:
        return None
    timestamp, address = match.groups()
    # a double slash made single by some writers (http:/a.example)
    address = re.sub(r'^(https?:)/(?!/)', r'\1//', address)
    return (timestamp if len(timestamp) == 14 else None), address


def _page_key(url):
    """Return an address as the archive tells pages apart (no scheme, no www.)."""
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix('www.')
    return urlunsplit(('', host, parts.path.rstrip('/'), parts.query, ''))


def shows_copy(url, answer):
    """Tell whether the archive shows the copy of an address (fetch.Answer)."""
    # a capture of the same page (http or https, with www. or not), at about
    # the time the address says (COPY_NEAR), any time for an address without
    # its 14 digits (/web/2019/..., /web/*/...); another page of the archive
    # (its home page...): shown when it answers
    if answer.http_status != 200:
        return False
    final = answer.final_url or ''
    asked, shown = copy_parts(url), copy_parts(final)
    if asked is None:
        return urlsplit(final).hostname == ARCHIVE_HOST
    if shown is None or _page_key(asked[1]) != _page_key(shown[1]):
        return False
    if asked[0] is None:
        return True
    if shown[0] is None:
        return False
    return abs(copy_time(shown[0]) - copy_time(asked[0])) <= COPY_NEAR


def due_copies(session, now, limit):
    """Return the copies the texts link to check now: never checked first."""
    return (
        session.query(LinkCheck)
        .filter(
            LinkCheck.host == ARCHIVE_HOST,
            or_(LinkCheck.next_check_at.is_(None), LinkCheck.next_check_at <= now),
        )
        .order_by(LinkCheck.next_check_at.nulls_first(), LinkCheck.url)
        .limit(limit)
        .all()
    )


def archive_host(session):
    """Return the host of the archive (LinkHost), created if needed (committed)."""
    host = session.get(LinkHost, ARCHIVE_HOST)
    if host is None:
        host = LinkHost(host=ARCHIVE_HOST)
        session.add(host)
        session.commit()
    return host


def due_condition(now):
    """Return the condition (SQL) of the links whose page is gone."""
    # not a copy of the archive (a lost copy: no copy of a copy)
    review = func.coalesce(LinkCheck.review, '')
    return and_(
        LinkCheck.host != ARCHIVE_HOST,
        review != GENUINE,
        LinkCheck.host.op('!~')(VIDEO_HOST),
        func.lower(func.coalesce(LinkCheck.final_url, '')).op('!~')(_VIDEO_URL),
        or_(
            LinkCheck.status.in_((DEAD, PARKED)),
            and_(
                LinkCheck.status == FAILING,
                LinkCheck.first_failure_at <= now - FAILING_FOR,
            ),
            LinkCheck.status == SUSPECT,
            review.in_((GONE, TAKEN_OVER)),
        ),
    )


def due_lookups(session, now, limit):
    """Return the links to look up now: never looked up first."""
    # still linked by a text (seen by the last sync), no decision of a
    # moderator; a link without copy again after NO_COPY_AGAIN
    return (
        session.query(LinkCheck)
        .filter(
            due_condition(now),
            LinkCheck.archive_review.is_(None),
            LinkCheck.last_seen_at >= now - timedelta(days=1),
            or_(
                LinkCheck.archive_looked_up_at.is_(None),
                and_(
                    LinkCheck.archive_url.is_(None),
                    LinkCheck.archive_looked_up_at < now - NO_COPY_AGAIN,
                ),
            ),
        )
        .order_by(
            LinkCheck.archive_looked_up_at.nulls_first(),
            (LinkCheck.status == DEAD).desc(),
            LinkCheck.url,
        )
        .limit(limit)
        .all()
    )


def taken_over(check):
    """Tell whether a domain may have changed hands (its last copies too)."""
    return check.status in (PARKED, SUSPECT) or check.review == TAKEN_OVER


def added_at(session, url):
    """Return when a link was added to a collaborative text, as far as known."""
    # recorded since #2865, and the first version of a text holding the
    # address (as written alone too: without its scheme), descriptions only:
    # the earliest. The history counts even when every occurrence is dated:
    # a recorded date can be later than the address (a label changed to the
    # address of another site dates the link again, see linkcheck.labels)
    recorded = session.execute(
        select(func.min(ExternalLink.added_at)).where(ExternalLink.url == url)
    ).scalar()
    # the versions whose description holds the address whole (not a longer
    # one: /voie in /voie2), the first one
    written = url.split('://', 1)[-1]
    whole = re.compile(r'(?<![\w.-])' + replace.whole(written))
    versions = session.execute(
        select(HistoryMetaData.written_at, ArchiveDocumentLocale.description)
        .select_from(DocumentVersion)
        .join(
            HistoryMetaData, HistoryMetaData.id == DocumentVersion.history_metadata_id
        )
        .join(
            ArchiveDocumentLocale,
            ArchiveDocumentLocale.id == DocumentVersion.document_locales_archive_id,
        )
        .where(
            DocumentVersion.document_id.in_(
                select(ExternalLink.document_id).where(ExternalLink.url == url)
            ),
            func.strpos(ArchiveDocumentLocale.description, written) > 0,
        )
        .order_by(HistoryMetaData.written_at)
    )
    written_at = next(
        (date for date, text in versions if whole.search(text)),
        None,
    )
    dates = [date for date in (recorded, written_at) if date is not None]
    return min(dates) if dates else None


class Archive:
    """The requests to the archive: one at a time, a pause between two."""

    def __init__(self, pause=PAUSE):
        self.pause = pause
        self.requests = 0

    def get(self, url):
        """Request the archive; raise Refused unless it answers."""
        if self.requests and self.pause:
            time.sleep(self.pause)
        self.requests += 1
        answer = fetch(url)
        if answer.error or answer.http_status is None:
            raise Refused(answer.error or 'no answer')
        if answer.http_status == 429 or answer.http_status >= 500:
            raise Refused(str(answer.http_status))
        return answer

    def captures(self, url, bounds):
        """Return the good captures of a page (timestamp, mimetype), as asked."""
        # bounds: from/to (14 digits), limit (1: the first, -1: the last)
        query = '&'.join(
            [
                f'url={quote(url, safe="")}',
                'fl=timestamp,mimetype',
                'filter=statuscode:200',
                *(f'{key}={value}' for key, value in bounds.items()),
            ]
        )
        answer = self.get(f'{_CDX}?{query}')
        if answer.http_status != 200 or not answer.content_type.startswith(
            'text/plain'
        ):
            # the page of the archive saying it is offline...
            raise Refused(f'search answered {answer.http_status} {answer.content_type}')
        captures = []
        for line in answer.text.splitlines():
            parts = line.split()
            if len(parts) == 2 and re.fullmatch(r'\d{14}', parts[0]):
                captures.append((parts[0], parts[1]))
        return captures

    def page(self, timestamp, url):
        """Return a captured page as captured (not in the frame of the archive)."""
        return self.get(f'https://{ARCHIVE_HOST}/web/{timestamp}id_/{url}')

    def copy(self, url):
        """Request a copy the texts link; raise Refused unless the archive answers."""
        # an error of the address only (a port, a redirection elsewhere...):
        # the answer, a failure of this copy, the archive does not wait
        if self.requests and self.pause:
            time.sleep(self.pause)
        self.requests += 1
        return copy_answer(fetch(url))


def copy_answer(answer):
    """Return the answer of the archive to a copy; raise Refused if it tells nothing."""
    if answer.error in _ARCHIVE_ERRORS or (
        answer.error is None and answer.http_status is None
    ):
        raise Refused(answer.error or 'no answer')
    if answer.http_status is not None and (
        answer.http_status == 429 or answer.http_status >= 500
    ):
        raise Refused(str(answer.http_status))
    return answer


def _stamp(moment):
    return moment.astimezone(UTC).strftime('%Y%m%d%H%M%S')


def choose(archive, url, check, added):
    """Return the capture to propose (timestamp, mimetype), else None."""
    # before: the last one before the page was last seen fine, else after;
    # after: the first one after the link was added, else before
    if check.last_ok_at is not None and not taken_over(check):
        reference, after_first = check.last_ok_at, False
    elif added is not None:
        reference, after_first = added, True
    else:
        captures = archive.captures(url, {'limit': -1})
        return captures[-1] if captures else None
    before = {'to': _stamp(reference), 'limit': -1}
    # none before: the first one after, not before the link was (re)added
    start = max(reference, added) if added is not None else reference
    after = {'from': _stamp(start), 'limit': 1}
    for bounds in (after, before) if after_first else (before, after):
        captures = archive.captures(url, bounds)
        if captures:
            return captures[-1] if bounds is before else captures[0]
    return None


def _text(page):
    # an unclosed one: the rest of the page (one scan, not one per tag)
    page = re.sub(r'(?is)<(script|style)\b.*?(?:</\1\s*>|\Z)', ' ', page)
    return ' '.join(re.sub(r'<[^>]+>', ' ', page).split())


def _home_title(title, home):
    """Tell whether a title is the one of a home page (Home, Accueil..., the site's)."""
    words = re.findall(r'\w+', (title or '').casefold())
    if words and words[0] in _HOME_WORDS:
        return True
    # the title of the home page and a language: "Home it, Rhätische Bahn"
    home_words = set(re.findall(r'\w+', (home or '').casefold()))
    extra = set(words) - home_words
    return bool(home_words and extra) and all(len(w) == 2 for w in extra)


def home_doubt(archive, url, timestamp, answer):
    """Tell whether a copy is the home page of its site (one request more)."""
    parts = urlsplit(url)
    if c.is_home(url):
        return False
    home = archive.page(
        timestamp, urlunsplit((parts.scheme, parts.netloc, '/', '', ''))
    )
    if home.http_status != 200 or not home.text:
        return False
    if _home_title(answer.title, home.title):
        return True
    ratio = difflib.SequenceMatcher(
        None, _text(home.text)[:5000], _text(answer.text)[:5000], autojunk=False
    ).ratio()
    return ratio >= _HOME_SIMILARITY


def doubts(archive, url, check, timestamp, mimetype):
    """Return what a moderator should look at in a copy, and its title."""
    if 'html' not in mimetype:
        return [DOUBT_FILE], None
    answer = archive.page(timestamp, url)
    if answer.http_status != 200:
        return [DOUBT_NOT_FOUND], None
    found = []
    if c.not_found_title(answer.title):
        found.append(DOUBT_NOT_FOUND)
    if c.parked_page(answer.text):
        found.append(DOUBT_PARKED)
    if c.title_changed(check.first_title, answer.title):
        found.append(DOUBT_TITLE)
    if not found and home_doubt(archive, url, timestamp, answer):
        found.append(DOUBT_HOME)
    return found, answer.title


def look_up(session, archive, check, now):
    """Look up the copy of a link and record it (none: archive_url NULL)."""
    # the address without its #anchor (the archive knows pages); the copy
    # gets it back
    parts = urlsplit(check.url)
    page = urlunsplit(parts._replace(fragment=''))
    added = added_at(session, check.url)
    # the review decided by now (taken over...): the commit below does not
    # expire the link (expire_on_commit=False in checker._run)
    session.refresh(check)
    # no transaction open during the requests to the archive
    session.commit()
    capture = choose(archive, page, check, added)
    found, title = [], None
    if capture is not None:
        found, title = doubts(archive, page, check, *capture)
    # a moderator may have decided during the requests: the copy they chose
    # (or refused) stays
    session.refresh(check, with_for_update=True)
    check.archive_looked_up_at = now
    if check.archive_review is not None:
        return
    if capture is None:
        check.archive_url = None
        check.archive_captured_at = None
        check.archive_title = None
        check.archive_doubts = None
        return
    timestamp, _ = capture
    check.archive_url = copy_address(timestamp, check.url)
    check.archive_captured_at = copy_time(timestamp)
    check.archive_title = title[:300] if title else None
    check.archive_doubts = ','.join(found) or None


def refused(host, now):
    """Wait before asking the archive again, longer at each refusal in a row."""
    host.inconclusive = (host.inconclusive or 0) + 1
    wait = min(REFUSED_WAIT * 2 ** min(host.inconclusive - 1, 6), REFUSED_WAIT_MAX)
    host.next_request_at = now + wait


def run(session, now, lookups=LOOKUPS_PER_RUN, archive=None):
    """Look up the copies of a few links (each committed); the requests made."""
    if lookups <= 0:
        return 0
    host = archive_host(session)
    if host.next_request_at is not None and host.next_request_at > now:
        return 0
    archive = archive or Archive()
    for check in due_lookups(session, now, lookups):
        url = check.url
        try:
            look_up(session, archive, check, now)
            host.inconclusive = 0
            session.commit()
        except Refused as e:
            session.rollback()
            log.warning('Wayback: the archive refused (%s), waiting', e)
            refused(host, now)
            session.commit()
            break
        except Exception:
            # an odd answer must not stop the lookups: this link waits as one
            # without copy
            log.exception('Wayback: looking up %s failed', url)
            session.rollback()
            session.query(LinkCheck).filter(LinkCheck.url == url).update(
                {LinkCheck.archive_looked_up_at: now}, synchronize_session=False
            )
            session.commit()
    return archive.requests
