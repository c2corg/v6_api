"""Check the links to other sites of the texts of collaborative documents.

Calmly: a few requests per run (link_checker.requests_per_run), one URL per
host per run, the robots.txt of the sites respected (the URLs it forbids are
marked blocked without any request, many per run). A URL is checked again
a month after it was fine, a week after it failed; dead after failing a few
times, weeks apart (see apply), at once when it points to a file of a
computer (http://file:///C:/...). A host that keeps answering nothing
conclusive (403 to robots...) is asked again later and later. Nothing is
shown yet: the moderators will review the results, and genuine links will
lose rel="nofollow ugc". After the checks, a copy of the Wayback Machine the
texts link is checked (check_copies: still shown by the archive, again after
years), and the archived copies of a few links whose page is gone are looked
up (linkcheck.wayback).
"""

import logging
import secrets
import time
import urllib.robotparser
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.orm import Session

from c2corg_api.linkcheck import classify as c
from c2corg_api.linkcheck import rel, wayback
from c2corg_api.linkcheck.fetch import USER_AGENT, fetch
from c2corg_api.models.document import Document
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import (
    BLOCKED,
    DEAD,
    FAILING,
    GENUINE,
    TRUSTED,
    UNCHECKED,
    LinkCheck,
    LinkHost,
)
from c2corg_api.views.document_links import collaborative

log = logging.getLogger(__name__)

REQUESTS_PER_RUN = 10

# a key of pg_try_advisory_lock: one run at a time, whatever the processes
_LOCK_KEY = 0x6C696E6B  # "link"

# next_check_at of a URL a moderator asked to check again: before all the
# others, even the never checked ones (in the order of the due checks)
RECHECK_AT = datetime(2000, 1, 1, tzinfo=UTC)
NEVER_CHECKED = datetime(2000, 1, 2, tzinfo=UTC)

OK_INTERVAL = timedelta(days=30)
FAILING_INTERVAL = timedelta(days=7)
DEAD_INTERVAL = timedelta(days=90)
ROBOTS_INTERVAL = timedelta(days=7)
# between two requests to a host
HOST_INTERVAL = timedelta(minutes=1)
# a host whose robots.txt could not be read is tried again later
HOST_RETRY = timedelta(hours=6)
# a host answering nothing conclusive that many times in a row (403 to
# robots, 429, 5xx, timeouts...) waits HOST_BACKOFF, doubled at each new
# inconclusive answer up to HOST_BACKOFF_MAX: its other URLs wait with it
HOST_BACKOFF_AFTER = 5
HOST_BACKOFF = timedelta(days=1)
HOST_BACKOFF_MAX = timedelta(days=30)
# dead: that many consecutive failures, the first one that long before
DEAD_FAILURES = 3
DEAD_AFTER = timedelta(days=14)
# a URL no text links any more is forgotten after
FORGET_AFTER = timedelta(days=90)
# the due URLs that the robots.txt of their host (read lately) forbids, marked
# blocked at most that many per run: no request to the site, so not one URL
# per host per run
ROBOTS_BLOCKS_PER_RUN = 1000

# a site reachable when the network works, checked before each run: an
# outage of the network or of the DNS must not count as failures
CANARY_URL = 'https://www.wikipedia.org/robots.txt'


# the system's random source (Bandit B311 on the random module)
_random = secrets.SystemRandom()


def _jitter(interval):
    """Spread the checks: ±20 %."""
    return interval * _random.uniform(0.8, 1.2)


def sync_link_checks(session, now):
    """Add the URLs newly linked by collaborative documents, forget the old ones."""
    # (added or seen again, forgotten). The documents shown: not merged (a
    # deleted document has no locale any more, so no link). The copies of the
    # Wayback Machine too: checked apart (check_copies).
    urls = (
        select(ExternalLink.url, func.min(ExternalLink.host).label('host'))
        .join(Document, Document.document_id == ExternalLink.document_id)
        .where(
            Document.redirects_to.is_(None),
            collaborative(Document),
        )
        .group_by(ExternalLink.url)
    )
    rows = session.execute(urls).all()
    seen = 0
    for start in range(0, len(rows), 1000):
        batch = rows[start : start + 1000]
        statement = insert(LinkCheck).values(
            [
                {
                    'url': url,
                    'host': host,
                    'status': UNCHECKED,
                    'failures': 0,
                    'last_seen_at': now,
                }
                for url, host in batch
            ]
        )
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[LinkCheck.url],
                set_={'last_seen_at': statement.excluded.last_seen_at},
            )
        )
        hosts = sorted({host for _, host in batch})
        session.execute(
            insert(LinkHost)
            .values([{'host': host} for host in hosts])
            .on_conflict_do_nothing(index_elements=[LinkHost.host])
        )
        seen += len(batch)
    # but a link with a decision on its archived copy: it holds if the
    # address is written again
    forgotten = (
        session.query(LinkCheck)
        .filter(
            LinkCheck.last_seen_at < now - FORGET_AFTER,
            LinkCheck.archive_review.is_(None),
        )
        .delete(synchronize_session=False)
    )
    return seen, forgotten


def due_checks(session, now, limit):
    """Return the URLs to check now: one per host, the most overdue first."""
    # asked by a moderator first (RECHECK_AT), then never checked, then by date;
    # not the copies of the archive (check_copies)
    order = (func.coalesce(LinkCheck.next_check_at, NEVER_CHECKED),)
    per_host = (
        select(LinkCheck.url)
        .join(LinkHost, LinkHost.host == LinkCheck.host)
        .where(
            LinkCheck.host != wayback.ARCHIVE_HOST,
            or_(LinkCheck.next_check_at.is_(None), LinkCheck.next_check_at <= now),
            or_(LinkHost.next_request_at.is_(None), LinkHost.next_request_at <= now),
        )
        .ext(distinct_on(LinkCheck.host))
        .order_by(LinkCheck.host, *order, LinkCheck.url)
        .subquery()
    )
    # among as due, the hosts requested the longest ago (never first): the
    # runs go round all the hosts, not the first ones of the alphabet
    return (
        session.query(LinkCheck)
        .join(LinkHost, LinkHost.host == LinkCheck.host)
        .filter(LinkCheck.url.in_(select(per_host.c.url)))
        .order_by(
            *order,
            LinkHost.next_request_at.is_(None).desc(),
            LinkHost.next_request_at,
            LinkCheck.url,
        )
        .limit(limit)
        .all()
    )


def robots_url(url):
    """Return the address of the robots.txt of the site of a URL."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, '/robots.txt', '', ''))


def robots_due(host_row, now):
    """Tell whether the robots.txt of a host is to read (again): after a week."""
    fetched_at = host_row.robots_fetched_at
    return fetched_at is None or fetched_at < now - ROBOTS_INTERVAL


def robots_allow(host_row, url, now):
    """Tell whether robots.txt lets us check the URL; None: unknown (try later)."""
    # (allowed, requested): the robots.txt is read again after a week
    requested = robots_due(host_row, now)
    answer = fetch(robots_url(url)) if requested else None
    return robots_read(host_row, url, answer, now), requested


def robots_read(host_row, url, answer, now):
    """Tell whether robots.txt lets us check the URL, from its answer if read now."""
    # answer: the robots.txt just requested (fetch.Answer), kept for the host;
    # None: the one kept is read. As Google: none (4xx) allows everything;
    # unreachable or 5xx: None (unknown, try later).
    if answer is not None:
        status = answer.http_status
        if c.classify(url, answer) in c.FAILURES and answer.error:
            # no such domain, a private address...: the check of the page
            # will tell (a failure)
            return True
        if answer.error or status is None or status >= 500:
            return None
        content_type = answer.content_type.lower()
        # a robots.txt answered with a page (an error page...) is no robots.txt
        if 200 <= status < 300 and 'html' not in content_type:
            host_row.robots_txt = answer.text
        else:
            host_row.robots_txt = None
        host_row.robots_fetched_at = now
    parser = urllib.robotparser.RobotFileParser()
    parser.parse((host_row.robots_txt or '').splitlines())
    return parser.can_fetch(USER_AGENT, url)


def apply(check, outcome, answer, now):
    """Record the outcome of a check of a URL (models.link_check.LinkCheck)."""
    check.last_checked_at = now
    if answer is not None:
        check.http_status = answer.http_status
        check.error = answer.error
        check.final_url = answer.final_url if answer.final_url != check.url else None
        check.permanent = answer.permanently_moved if check.final_url else None
        check.last_title = answer.title
    if outcome in c.UNUSABLE:
        # never a page of the web: dead at once
        check.http_status = None
        check.error = outcome
        check.final_url = None
        check.permanent = None
        check.failures = (check.failures or 0) + 1
        check.first_failure_at = check.first_failure_at or now
        check.status = DEAD
        check.next_check_at = now + _jitter(DEAD_INTERVAL)
        return
    if outcome in c.FAILURES:
        if outcome != c.FAILURE:
            # why, the answer being fine: redirected to the home page...
            check.error = outcome
        check.failures = (check.failures or 0) + 1
        check.first_failure_at = check.first_failure_at or now
        dead = (
            check.failures >= DEAD_FAILURES
            and now - check.first_failure_at >= DEAD_AFTER
        )
        check.status = DEAD if dead else FAILING
        check.next_check_at = now + _jitter(DEAD_INTERVAL if dead else FAILING_INTERVAL)
        return
    if outcome == c.INCONCLUSIVE:
        # the status stays: a site down for a while, blocking us...
        check.next_check_at = now + _jitter(FAILING_INTERVAL)
        return
    check.next_check_at = now + _jitter(OK_INTERVAL)
    if outcome == c.BLOCKED:
        check.status = BLOCKED
        return
    check.failures = 0
    check.first_failure_at = None
    check.status = outcome
    if outcome in (c.OK, c.MOVED):
        check.last_ok_at = now
        if check.first_title is None:
            check.first_title = answer.title
    elif outcome == c.SUSPECT:
        # why: its title changed completely, or a spam word appeared in it
        check.error = c.suspect_reason(answer.title, check.first_title)
        if check.review == GENUINE:
            # reviewed genuine until the page changes (the title of reference
            # is the one seen at the review: a spam word already there is no
            # change)
            check.review = None
            check.reviewed_by = None
            check.reviewed_at = None


def check_link(session, check, host_row, now):
    """Check one URL (robots.txt first); return the number of requests made."""
    # credited as rendered so far (at the time of its last check): a change
    # renders the documents showing it again (see linkcheck.rel)
    credited = rel.is_credited(check, host_row.review, check.last_checked_at or now)
    requests = _check_link(session, check, host_row, now)
    if rel.is_credited(check, host_row.review, now) != credited:
        session.flush()
        rel.invalidate(session, [check.url])
    return requests


def host_backoff(host_row, outcome, now):
    """Count the inconclusive answers of a host; return when to ask it again."""
    # a site down a few minutes or a 403 now and then: the next minute; a site
    # refusing robots (gallica.bnf.fr...): after a day, two, four... a month
    if outcome != c.INCONCLUSIVE:
        host_row.inconclusive = 0
        return now + HOST_INTERVAL
    host_row.inconclusive = (host_row.inconclusive or 0) + 1
    beyond = host_row.inconclusive - HOST_BACKOFF_AFTER
    if beyond < 0:
        return now + HOST_INTERVAL
    # (2 ** 5 days > 30 days: no bigger power needed)
    wait = min(HOST_BACKOFF * 2 ** min(beyond, 5), HOST_BACKOFF_MAX)
    return now + _jitter(wait)


def _check_link(session, check, host_row, now):
    if unusable := c.unusable(check.url):
        # no request
        apply(check, unusable, None, now)
        return 0
    allowed, requests = robots_allow(host_row, check.url, now)
    if allowed is None:
        host_row.next_request_at = now + HOST_RETRY
        return requests
    if not allowed:
        apply(check, c.BLOCKED, None, now)
        host_row.next_request_at = now + HOST_INTERVAL
        return requests
    if requests:
        # one request per second to a host
        time.sleep(1)
    answer = fetch(check.url)
    requests += 1
    outcome = c.classify(check.url, answer, check.first_title)
    if outcome in (c.OK, c.MOVED) and https_upgrade(answer):
        requests += 1
    apply(check, outcome, answer, now)
    host_row.next_request_at = host_backoff(host_row, outcome, now)
    if outcome == c.INCONCLUSIVE:
        _wait_with_trusted_host(session, host_row)
    return requests


def _wait_with_trusted_host(session, host_row):
    """Check the URLs of a trusted host that keeps refusing at its next try only."""
    # Gallica behind a bot challenge...: its URLs are not due meanwhile (not
    # counted as to check), the next try checks one; once it answers again,
    # its URLs are checked as the others
    if host_row.review != TRUSTED or (host_row.inconclusive or 0) < HOST_BACKOFF_AFTER:
        return
    session.query(LinkCheck).filter(
        LinkCheck.host == host_row.host,
        or_(
            LinkCheck.next_check_at.is_(None),
            LinkCheck.next_check_at < host_row.next_request_at,
        ),
    ).update(
        {LinkCheck.next_check_at: host_row.next_request_at},
        synchronize_session=False,
    )


def check_copy(archive, check, now):
    """Check that the archive still shows a copy (wayback.Archive); raise Refused."""
    # what it shows is not looked at: a capture does not change
    answer = archive.copy(check.url)
    shown = wayback.shows_copy(check.url, answer)
    apply(check, c.OK if shown else c.FAILURE, answer, now)
    # the closest capture the archive sent to is no new address to write
    check.final_url = None
    check.permanent = None
    if shown:
        check.next_check_at = now + _jitter(wayback.COPY_INTERVAL)
    elif answer.http_status == 200:
        # another capture of the page, or another page
        check.error = wayback.OTHER_CAPTURE


def check_copies(session, archive, now, limit=wayback.COPY_CHECKS_PER_RUN):
    """Check a few copies of the archive the texts link (each committed)."""
    # as the lookups of copies: none while the archive makes us wait
    host = wayback.archive_host(session)
    if host.next_request_at is not None and host.next_request_at > now:
        return
    for check in wayback.due_copies(session, now, limit):
        url = check.url
        try:
            session.refresh(check)
            session.commit()
            check_copy(archive, check, now)
            host.inconclusive = 0
            session.commit()
        except wayback.Refused as e:
            session.rollback()
            log.warning('Link checker: the archive refused (%s), waiting', e)
            wayback.refused(host, now)
            session.commit()
            return
        except Exception:
            # one odd answer must not stop the runs: this copy waits
            log.exception('Link checker: checking %s failed', url)
            session.rollback()
            session.query(LinkCheck).filter(LinkCheck.url == url).update(
                {LinkCheck.next_check_at: now + FAILING_INTERVAL},
                synchronize_session=False,
            )
            session.commit()


def block_by_robots(session, now, limit=ROBOTS_BLOCKS_PER_RUN):
    """Mark blocked the due URLs their host's robots.txt forbids; return how many."""
    # robots.txt as read by the checks (at most a week old): no request here.
    # A host whose robots.txt forbids nothing is not even looked at.
    rows = (
        session.query(LinkCheck, LinkHost)
        .join(LinkHost, LinkHost.host == LinkCheck.host)
        .filter(
            or_(LinkCheck.next_check_at.is_(None), LinkCheck.next_check_at <= now),
            LinkHost.robots_fetched_at >= now - ROBOTS_INTERVAL,
            LinkHost.robots_txt.ilike('%disallow%'),
        )
        .order_by(LinkCheck.host, LinkCheck.url)
        .all()
    )
    parsers = {}
    blocked = []
    changed = []
    for check, host_row in rows:
        if len(blocked) >= limit:
            break
        parser = parsers.get(host_row.host)
        if parser is None:
            parser = urllib.robotparser.RobotFileParser()
            parser.parse(host_row.robots_txt.splitlines())
            parsers[host_row.host] = parser
        if parser.can_fetch(USER_AGENT, check.url):
            continue
        # (as check_link) the documents showing it rendered again if its credit
        # changes
        when = check.last_checked_at or now
        credited = rel.is_credited(check, host_row.review, when)
        apply(check, c.BLOCKED, None, now)
        if rel.is_credited(check, host_row.review, now) != credited:
            changed.append(check.url)
        blocked.append(check.url)
    session.flush()
    if changed:
        rel.invalidate(session, changed)
    return len(blocked)


def _content_kind(answer):
    return answer.content_type.split(';')[0].strip().lower()


def https_upgrade(answer, pause=True, timeout=None):
    """Try the https address of a page that answers over http; whether it does."""
    # Many links are http:// to sites that answer over https too (browsers
    # often go there themselves: HSTS, "https first"). The same page over https
    # (2xx, valid certificate, not redirected, same title, same kind of
    # content) is then the address to write: answer.upgraded. One request
    # more, after a second (pause), to the same host, of at most timeout
    # seconds (else fetch.TOTAL_TIMEOUT).
    final = answer.final_url
    if (
        answer.error
        or answer.http_status is None
        or not 200 <= answer.http_status < 300
        or not final.lower().startswith('http://')
    ):
        return False
    secure = 'https://' + final[len('http://') :]
    if pause:
        time.sleep(1)
    other = fetch(secure) if timeout is None else fetch(secure, timeout=timeout)
    if (
        other.error
        or other.http_status is None
        or not 200 <= other.http_status < 300
        or other.final_url != secure
        or (other.title or None) != (answer.title or None)
        or _content_kind(other) != _content_kind(answer)
    ):
        return False
    answer.upgraded = secure
    return True


def _postpone(session, url, host, now):
    """Check a URL again later, after an unexpected error (logged)."""
    session.query(LinkCheck).filter(LinkCheck.url == url).update(
        {LinkCheck.next_check_at: now + FAILING_INTERVAL}, synchronize_session=False
    )
    session.query(LinkHost).filter(LinkHost.host == host).update(
        {LinkHost.next_request_at: now + HOST_INTERVAL}, synchronize_session=False
    )
    session.commit()


def network_ok():
    """Tell whether a well-known site answers: else the run is skipped."""
    return fetch(CANARY_URL, read_body=False).http_status is not None


def run(bind, requests_per_run=REQUESTS_PER_RUN, now=None, archive_lookups=0):
    """Sync the URLs, check the due ones; return the number of requests made."""
    # archive_lookups: links whose archived copy is looked up then (wayback)
    # One run at a time (an advisory lock held by a connection of its own);
    # each URL checked is committed at once. The lock belongs to the session
    # of the connection, not to a transaction: in autocommit, the connection
    # does not stay "idle in transaction" the whole run.
    with bind.connect().execution_options(isolation_level='AUTOCOMMIT') as lock:
        if not lock.execute(
            text('select pg_try_advisory_lock(:key)'), {'key': _LOCK_KEY}
        ).scalar():
            log.info('Link checker: another run is going on')
            return 0
        try:
            return _run(bind, requests_per_run, now, archive_lookups)
        finally:
            lock.execute(text('select pg_advisory_unlock(:key)'), {'key': _LOCK_KEY})


def _run(bind, requests_per_run, now, archive_lookups=0):
    # the objects stay loaded at commit: the commit before the requests of a
    # URL (see run_in) leaves no transaction open while they go on
    with Session(bind, expire_on_commit=False) as session:
        return run_in(session, requests_per_run, now, archive_lookups)


def run_in(session, requests_per_run, now=None, archive_lookups=0):
    """Sync the URLs and check the due ones in a session (each URL committed)."""
    start = now or datetime.now(UTC)
    seen, forgotten = sync_link_checks(session, start)
    session.commit()
    log.info('Link checker: %d URLs linked, %d forgotten', seen, forgotten)
    if not network_ok():
        log.warning('Link checker: the network does not answer, no check')
        return 0
    requests = 0
    for check in due_checks(session, start, requests_per_run):
        if requests >= requests_per_run:
            break
        url, host = check.url, check.host
        try:
            # as decided by now (a moderator's review), then no transaction
            # open during the requests to the site (seconds, a whole run in all)
            session.refresh(check)
            host_row = session.get(LinkHost, host)
            session.commit()
            requests += check_link(session, check, host_row, now or datetime.now(UTC))
            session.commit()
        except Exception:
            # one odd page must not stop the runs: it waits, the others go on
            log.exception('Link checker: checking %s failed', url)
            session.rollback()
            _postpone(session, url, host, now or datetime.now(UTC))
    log.info('Link checker: %d requests', requests)
    # with the robots.txt just read too
    blocked = block_by_robots(session, now or datetime.now(UTC))
    session.commit()
    if blocked:
        log.info('Link checker: %d URLs blocked by robots.txt', blocked)
    if archive_lookups:
        # one client: its pause between two requests holds for both
        archive = wayback.Archive()
        check_copies(session, archive, now or datetime.now(UTC))
        wayback.run(session, now or datetime.now(UTC), archive_lookups, archive)
        log.info('Link checker: %d requests to the archive', archive.requests)
        requests += archive.requests
    return requests
