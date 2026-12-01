"""The links to other sites of the collaborative documents, as checked (moderation).

The link checker of the scheduler (c2corg_api.linkcheck) keeps
guidebook.link_checks: the moderators list the links that need a look, by
host, with the documents showing them, and review them: a link still
genuine (it may lose rel="nofollow ugc" later), gone (not the right page any
more), a domain taken over, a host trusted; or ask for a check again. The
links of a site the checker cannot read (it refuses robots) are checked by
hand, again after a year (`hand`).
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, array_agg

from c2corg_api.linkcheck import rel
from c2corg_api.linkcheck.checker import HOST_BACKOFF_AFTER, RECHECK_AT
from c2corg_api.models import DBSession
from c2corg_api.models.document import Document
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import (
    BLOCKED,
    DEAD,
    FAILING,
    GENUINE,
    GONE,
    MOVED,
    OFFSITE,
    OK,
    PARKED,
    STATUSES,
    SUSPECT,
    TAKEN_OVER,
    TRUSTED,
    UNCHECKED,
    LinkCheck,
    LinkHost,
)
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import OneOf, Str
from c2corg_api.views.document_links import collaborative
from c2corg_api.views.image_embeds import (
    LIMIT_DEFAULT,
    LIMIT_MAX,
    document_locales,
    title_fields,
)
from c2corg_api.views.resource import write

# a status of the list (not of the checks): a link a moderator said gone
# (not the right page any more), whatever the checker says
GONE_STATUS = GONE

# listed by default: the links that need a look
DEFAULT_STATUSES = (GONE_STATUS, DEAD, FAILING, PARKED, SUSPECT, OFFSITE)

# the order of the statuses in the counts
STATUS_ORDER = (
    GONE_STATUS,
    DEAD,
    FAILING,
    PARKED,
    SUSPECT,
    OFFSITE,
    MOVED,
    BLOCKED,
    OK,
    UNCHECKED,
)

# a link of a site the checker cannot read, checked by hand: again after
HAND_CHECK_VALID = timedelta(days=365)

# the status of a link in the list: gone when a moderator said so
_listed_status = case((LinkCheck.review == GONE, GONE_STATUS), else_=LinkCheck.status)

# a host the checker cannot read: it keeps answering nothing conclusive
_uncheckable = LinkHost.inconclusive >= HOST_BACKOFF_AFTER

# the documents shown per link at most (the others are counted)
DOCUMENTS_MAX = 20


def _shown_urls():
    """Select the URLs linked by collaborative documents shown (not merged)."""
    return (
        select(ExternalLink.url)
        .join(Document, Document.document_id == ExternalLink.document_id)
        .where(Document.redirects_to.is_(None), collaborative(Document))
    )


def _search(q):
    """Return the condition (SQL) of the links whose address contains a text."""
    escaped = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return LinkCheck.url.ilike(f'%{escaped}%', escape='\\')


def _hand_check_due(now):
    """Return the condition (SQL) of the links to check by hand (again)."""
    # of a site the checker cannot read, never checked by hand or a year ago,
    # but those said gone or taken over (listed as such)
    return and_(
        _uncheckable,
        func.coalesce(LinkCheck.review, '').notin_((GONE, TAKEN_OVER)),
        or_(
            LinkCheck.reviewed_at.is_(None),
            LinkCheck.reviewed_at < now - HAND_CHECK_VALID,
        ),
    )


def _conditions(host=None, reviewed=False, q=None):
    """Return the conditions on the checks (SQL), but their status."""
    conditions = [LinkCheck.url.in_(_shown_urls())]
    if host:
        conditions.append(LinkCheck.host == host.lower())
    if q:
        conditions.append(_search(q))
    if reviewed is None:
        return conditions
    # reviewed: a link said genuine, or one of a trusted host (no takeover);
    # a link taken over stays listed until removed. A review does not keep a
    # link the review does not credit from being listed either way: dead,
    # failing, parked, gone, and suspect (but reviewed genuine since)
    is_reviewed = or_(
        func.coalesce(LinkCheck.review, '') == GENUINE,
        func.coalesce(LinkHost.review, '') == TRUSTED,
    )
    failed = or_(
        LinkCheck.status.in_((DEAD, FAILING, PARKED)),
        and_(
            LinkCheck.status == SUSPECT,
            func.coalesce(LinkCheck.review, '') != GENUINE,
        ),
        func.coalesce(LinkCheck.review, '') == GONE,
    )
    conditions.append(is_reviewed if reviewed else or_(~is_reviewed, failed))
    return conditions


def list_external_links(
    statuses, host, reviewed, offset, limit, q=None, hand=False, now=None
):
    """Return the checked links to other sites of collaborative documents, by host."""
    # hand: the links to check by hand (again), whatever their status and
    # review, the never checked by hand first
    now = now or datetime.now(UTC)
    base = select(LinkCheck).join(
        LinkHost, LinkHost.host == LinkCheck.host, isouter=True
    )
    conditions = _conditions(host, reviewed, q)
    counts = dict(
        DBSession.execute(
            base.with_only_columns(_listed_status, func.count())
            .where(*conditions)
            .group_by(_listed_status)
        ).all()
    )
    searched = _conditions(host, None, q)
    hand_checks = DBSession.execute(
        base.with_only_columns(func.count()).where(*searched, _hand_check_due(now))
    ).scalar()
    if hand:
        selected = [*searched, _hand_check_due(now)]
        order = (LinkCheck.host, LinkCheck.reviewed_at.nulls_first(), LinkCheck.url)
    else:
        selected = [*conditions, _listed_status.in_(statuses)]
        order = (LinkCheck.host, LinkCheck.url)
    total = DBSession.execute(
        base.with_only_columns(func.count()).where(*selected)
    ).scalar()
    rows = DBSession.execute(
        base.add_columns(
            LinkHost.review.label('host_review'),
            func.coalesce(_uncheckable, False).label('uncheckable'),
        )
        .where(*selected)
        .order_by(*order)
        .offset(offset)
        .limit(limit)
    ).all()
    documents = _documents([row.LinkCheck.url for row in rows])
    titles = document_locales(
        {d['document_id'] for docs in documents.values() for d in docs}
    )
    # import here: document_trash imports the views of the documents
    from c2corg_api.views.document_trash import _user, _users

    users = _users([row.LinkCheck.reviewed_by for row in rows])
    return {
        'total': total,
        'counts': {status: counts.get(status, 0) for status in STATUS_ORDER},
        'hand_checks': hand_checks,
        'links': [
            {
                **_link(
                    row.LinkCheck,
                    row.host_review,
                    documents.get(row.LinkCheck.url, []),
                    titles,
                ),
                'reviewed_by': _user(users, row.LinkCheck.reviewed_by),
                'host_uncheckable': row.uncheckable,
                'hand_check_due': row.uncheckable
                and _is_hand_check_due(row.LinkCheck, now),
            }
            for row in rows
        ],
    }


def _is_hand_check_due(check, now):
    """Tell whether a link of a site the checker cannot read needs a hand check."""
    if check.review in (GONE, TAKEN_OVER):
        return False
    return check.reviewed_at is None or check.reviewed_at < now - HAND_CHECK_VALID


def _documents(urls):
    """Return the collaborative documents linking each URL: {url: [doc]}."""
    if not urls:
        return {}
    rows = DBSession.execute(
        select(
            ExternalLink.url,
            ExternalLink.document_id,
            Document.type,
            array_agg(
                aggregate_order_by(ExternalLink.lang.distinct(), ExternalLink.lang)
            ),
        )
        .join(Document, Document.document_id == ExternalLink.document_id)
        .where(
            ExternalLink.url.in_(urls),
            Document.redirects_to.is_(None),
            collaborative(Document),
        )
        .group_by(ExternalLink.url, ExternalLink.document_id, Document.type)
        .order_by(ExternalLink.url, ExternalLink.document_id.desc())
    ).all()
    documents = {}
    for url, document_id, document_type, langs in rows:
        documents.setdefault(url, []).append(
            {'document_id': document_id, 'document_type': document_type, 'langs': langs}
        )
    return documents


def _iso(value):
    return value.isoformat() if value else None


def _link(check, host_review, documents, titles):
    return {
        'url': check.url,
        'host': check.host,
        'host_review': host_review,
        'status': check.status,
        'http_status': check.http_status,
        # the kind of error (dns, tls, home, login...)
        'error': check.error,
        'final_url': check.final_url,
        'first_title': check.first_title,
        'last_title': check.last_title,
        'failures': check.failures,
        'first_failure_at': _iso(check.first_failure_at),
        'last_ok_at': _iso(check.last_ok_at),
        'last_checked_at': _iso(check.last_checked_at),
        'next_check_at': _iso(check.next_check_at),
        'review': check.review,
        'reviewed_at': _iso(check.reviewed_at),
        'documents_count': len(documents),
        'documents': [
            {**document, **title_fields(titles, document['document_id'])}
            for document in documents[:DOCUMENTS_MAX]
        ],
    }


def _statuses(value):
    """Return the statuses asked (comma separated), else the default ones."""
    if not value:
        return list(DEFAULT_STATUSES)
    return [
        status
        for status in value.split(',')
        if status in STATUSES or status == GONE_STATUS
    ]


def read_external_links(request):
    """List the checked links to other sites of collaborative documents."""
    # GET /documents/external-links?status=dead,failing&host=&reviewed=&q=&hand=
    # &offset=&limit=
    validated = request.validated
    return list_external_links(
        _statuses(validated.get('status')),
        validated.get('host'),
        bool(validated.get('reviewed')),
        validated.get('offset') or 0,
        min(validated.get('limit') or LIMIT_DEFAULT, LIMIT_MAX),
        q=(validated.get('q') or '').strip() or None,
        hand=bool(validated.get('hand')),
    )


class LinkReviewSchema(Schema):
    url: Str(max_length=2000, min_length=1)
    # None: no review any more
    review: OneOf([GENUINE, GONE, TAKEN_OVER]) = None


class HostReviewSchema(Schema):
    host: Str(max_length=255, min_length=1)
    review: OneOf([TRUSTED]) = None


class RecheckSchema(Schema):
    url: Str(max_length=2000, min_length=1)


def _validate_url(request, **kwargs):
    """Check that the URL is one of the link checks."""
    url = request.validated.get('url')
    if url is not None and DBSession.get(LinkCheck, url) is None:
        request.errors.add('body', 'url', 'not a checked link')


def _validate_host(request, **kwargs):
    """Check that the host is one of the hosts of the link checks."""
    host = request.validated.get('host')
    if host is not None and DBSession.get(LinkHost, host.lower()) is None:
        request.errors.add('body', 'host', 'not a checked host')


def _set_review(row, review, user_id):
    row.review = review
    row.reviewed_by = user_id if review else None
    row.reviewed_at = datetime.now(UTC) if review else None


def _check_at_next_run(check, host):
    """Check a link at the next run, before the others (see linkcheck.checker)."""
    # even the never checked ones
    check.next_check_at = RECHECK_AT
    if host is not None and host.inconclusive >= HOST_BACKOFF_AFTER:
        # a host waiting after answers telling nothing: asked at the next run
        # all the same (another inconclusive answer makes it wait again)
        host.next_request_at = None


@write(
    validators=[body_validator(LinkReviewSchema), _validate_url],
    permission='moderator',
    json=True,
)
def review_external_link(request):
    """Review a link: still genuine, or its domain taken over (or no review)."""
    # `POST` `/documents/external-links/review` {'url': ..., 'review': 'genuine'}
    check = DBSession.get(LinkCheck, request.validated['url'])
    review = request.validated.get('review')
    host = DBSession.get(LinkHost, check.host)
    host_review = host.review if host else None
    now = datetime.now(UTC)
    credited = rel.is_credited(check, host_review, now)
    _set_review(check, review, request.authenticated_userid)
    if review == GENUINE and check.last_title:
        # genuine until its title changes completely: from the one seen now
        check.first_title = check.last_title
    if review == GENUINE and check.status == SUSPECT:
        # credited at once; checked again at the next run, against the new
        # title: ok (or moved, offsite) instead of suspect
        _check_at_next_run(check, host)
    DBSession.flush()
    if rel.is_credited(check, host_review, now) != credited:
        rel.invalidate(DBSession, [check.url])
    return {'url': check.url, 'review': check.review}


@write(
    validators=[body_validator(HostReviewSchema), _validate_host],
    permission='moderator',
    json=True,
)
def review_external_host(request):
    """Trust a host: its links are genuine, even those not checked (or no review)."""
    # `POST` `/documents/external-links/review-host` {'host': ..., 'review': 'trusted'}
    host = DBSession.get(LinkHost, request.validated['host'].lower())
    urls = (
        DBSession.execute(select(LinkCheck.url).where(LinkCheck.host == host.host))
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    credited = rel.credited_urls(DBSession, urls, now)
    _set_review(host, request.validated.get('review'), request.authenticated_userid)
    DBSession.flush()
    # the links whose credit changed: their documents are rendered again
    rel.invalidate(DBSession, credited ^ rel.credited_urls(DBSession, urls, now))
    return {'host': host.host, 'review': host.review}


@write(
    validators=[body_validator(RecheckSchema), _validate_url],
    permission='moderator',
    json=True,
)
def recheck_external_link(request):
    """Check a link again at the next run of the checker."""
    # `POST` `/documents/external-links/recheck` {'url': ...}
    check = DBSession.get(LinkCheck, request.validated['url'])
    _check_at_next_run(check, DBSession.get(LinkHost, check.host))
    DBSession.flush()
    return {'url': check.url, 'next_check_at': _iso(check.next_check_at)}
