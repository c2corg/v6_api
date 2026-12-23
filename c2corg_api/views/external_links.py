"""The links to other sites of the collaborative documents, as checked (moderation).

The link checker of the scheduler (c2corg_api.linkcheck) keeps
guidebook.link_checks: the moderators list the links that need a look, by
host, with the documents showing them, and review them: a link still
genuine (it may lose rel="nofollow ugc" later), gone (not the right page any
more), a domain taken over, a host trusted; or ask for a check again. The
links of a site the checker cannot read (it refuses robots) are checked by
hand, again after a year (`hand`).
"""

import logging
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, case, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import aggregate_order_by, array_agg

from c2corg_api.httpexceptions import HTTPBadRequest
from c2corg_api.linkcheck import checker, rel, replace, wayback
from c2corg_api.linkcheck import classify as c
from c2corg_api.linkcheck.checker import HOST_BACKOFF_AFTER, RECHECK_AT
from c2corg_api.linkcheck.fetch import Answer
from c2corg_api.linkcheck.labels import is_other_site_label
from c2corg_api.linkcheck.video import video_key_sql
from c2corg_api.markdown import get_url_host
from c2corg_api.markdown.video import HOSTS_RE as VIDEO_HOSTS_RE
from c2corg_api.markdown.video import canonical as canonical_video
from c2corg_api.markdown.video import parse as parse_video
from c2corg_api.models import DBSession
from c2corg_api.models import video_check as v
from c2corg_api.models.cache_version import update_cache_version
from c2corg_api.models.document import Document
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import (
    ARCHIVE_REFUSED,
    ARCHIVE_VALIDATED,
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
from c2corg_api.models.user import User
from c2corg_api.models.video_check import VideoCheck
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import Bool, OneOf, Str
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.views.document import update_version
from c2corg_api.views.document_links import collaborative
from c2corg_api.views.image_embeds import (
    LIMIT_DEFAULT,
    LIMIT_MAX,
    document_locales,
    title_fields,
)
from c2corg_api.views.markdown import field_url, get_locale_references, markdown_keys
from c2corg_api.views.resource import write
from c2corg_api.web.responses.external_links import (
    ArchiveDecision,
    HostReview,
    LinkRecheck,
    LinkReplaced,
    LinkReview,
)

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

# a host the checker cannot read: it keeps answering nothing conclusive (not
# the archive: when it makes us wait, its copies are checked later)
_uncheckable = and_(
    LinkHost.inconclusive >= HOST_BACKOFF_AFTER,
    LinkHost.host != wayback.ARCHIVE_HOST,
)

# the documents shown per link at most (the others are counted)
DOCUMENTS_MAX = 20

# new links: added to a collaborative text that recently (by a contributor,
# not a moderator), and not reviewed yet
NEW_LINKS_DAYS = 30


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
    # but those said gone or taken over (listed as such), and those of a site
    # a moderator trusts (Gallica behind a bot challenge...)
    return and_(
        _uncheckable,
        func.coalesce(LinkHost.review, '') != TRUSTED,
        func.coalesce(LinkCheck.review, '').notin_((GONE, TAKEN_OVER)),
        or_(
            LinkCheck.reviewed_at.is_(None),
            LinkCheck.reviewed_at < now - HAND_CHECK_VALID,
        ),
    )


def _new_urls(now):
    """Select the URLs added lately to collaborative texts, and when last."""
    # by a contributor (a moderator's links, a replacement by a moderator, are
    # not new to review); the links of a document since merged or deleted are
    # not shown
    return (
        select(
            ExternalLink.url,
            func.max(ExternalLink.added_at).label('added_at'),
        )
        .join(Document, Document.document_id == ExternalLink.document_id)
        .join(User, User.id == ExternalLink.added_by)
        .where(
            ExternalLink.added_at >= now - timedelta(days=NEW_LINKS_DAYS),
            User.moderator.is_(False),
            Document.redirects_to.is_(None),
            collaborative(Document),
        )
        .group_by(ExternalLink.url)
        .subquery()
    )


# the videos their site says removed or not playable on other sites
# (linkcheck.video): the first ones of the `video` list
NOT_PLAYABLE = (v.GONE, v.RESTRICTED)


def _video_host():
    """Return the condition (SQL) of the links of the video sites."""
    return LinkCheck.host.op('~')(VIDEO_HOSTS_RE)


def _with_videos(base):
    """Join the links of a select to their videos (video_checks), if any."""
    provider, video_id = video_key_sql(LinkCheck.url)
    return base.join(
        VideoCheck,
        and_(VideoCheck.provider == provider, VideoCheck.video_id == video_id),
        isouter=True,
    )


def _not_reviewed():
    """Return the condition (SQL) of a link nobody reviewed, of a site not trusted."""
    return and_(
        LinkCheck.review.is_(None),
        func.coalesce(LinkHost.review, '') != TRUSTED,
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
    # failing, parked, gone, and suspect (but reviewed genuine since); nor a
    # link redirected to an address it may be replaced by (still to do)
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
        replace.replaceable(),
    )
    conditions.append(is_reviewed if reviewed else or_(~is_reviewed, failed))
    return conditions


def _archived(host=None, q=None):
    """Return the conditions (SQL) of the links whose texts link their copy now."""
    # whether texts still link them or not (replaced everywhere: none)
    conditions = [LinkCheck.archive_review == ARCHIVE_VALIDATED]
    if host:
        conditions.append(LinkCheck.host == host.lower())
    if q:
        conditions.append(_search(q))
    return conditions


def list_external_links(
    statuses,
    host,
    reviewed,
    offset,
    limit,
    q=None,
    hand=False,
    new=False,
    now=None,
    archived=False,
    video=False,
):
    """Return the checked links to other sites of collaborative documents, by host."""
    # hand: the links to check by hand (again), whatever their status and
    # review, the never checked by hand first. new: the links added lately
    # (NEW_LINKS_DAYS) and not reviewed, whatever their status, the last
    # added first. archived: the links replaced by their archived copy
    # (Wayback Machine), the last decided first, with the documents linking
    # the copy. video: the links of the video sites, whatever their status,
    # the ones their site says removed or not playable first (linkcheck.video:
    # the checker of the links sees a page there).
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
    new_urls = _new_urls(now)
    with_new = base.join(new_urls, new_urls.c.url == LinkCheck.url)
    new_links = DBSession.execute(
        with_new.with_only_columns(func.count()).where(*searched, _not_reviewed())
    ).scalar()
    archived_links = DBSession.execute(
        base.with_only_columns(func.count()).where(*_archived(host, q))
    ).scalar()
    with_videos = _with_videos(base)
    videos_not_playable = DBSession.execute(
        with_videos.with_only_columns(func.count()).where(
            *searched, _video_host(), VideoCheck.status.in_(NOT_PLAYABLE)
        )
    ).scalar()
    if video:
        base = with_videos
        selected = [*searched, _video_host()]
        order = (
            case(
                (VideoCheck.status == v.GONE, 0),
                (VideoCheck.status == v.RESTRICTED, 1),
                else_=2,
            ),
            LinkCheck.host,
            LinkCheck.url,
        )
    elif archived:
        selected = _archived(host, q)
        order = (LinkCheck.archive_reviewed_at.desc(), LinkCheck.url)
    elif new:
        base = with_new
        selected = [*searched, _not_reviewed()]
        order = (new_urls.c.added_at.desc(), LinkCheck.url)
    elif hand:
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
    if archived:
        # the documents linking the copy (the address itself: where it was
        # not replaced, to change by hand)
        copies = _documents([row.LinkCheck.archive_url for row in rows])
        for row in rows:
            documents[row.LinkCheck.url] = _merged(
                copies.get(row.LinkCheck.archive_url, [])
                + documents.get(row.LinkCheck.url, [])
            )
    copies = _copy_checks(rows)
    added_lately = _added_lately([row.LinkCheck.url for row in rows], new_urls)
    videos = _videos([row.LinkCheck.url for row in rows])
    titles = document_locales(
        {d['document_id'] for docs in documents.values() for d in docs}
    )
    # import here: document_trash imports the views of the documents
    from c2corg_api.views.document_trash import _user, _users

    users = _users(
        [row.LinkCheck.reviewed_by for row in rows]
        + [row.LinkCheck.archive_reviewed_by for row in rows]
        + [
            document['added_by']
            for docs in documents.values()
            for document in docs
            if document['added_by'] is not None
        ]
    )
    for docs in documents.values():
        for document in docs:
            document['added_by'] = _user(users, document['added_by'])
    return {
        'total': total,
        'counts': {status: counts.get(status, 0) for status in STATUS_ORDER},
        'hand_checks': hand_checks,
        # the links added lately, not reviewed (see `new`)
        'new_links': new_links,
        # the links replaced by their archived copy (see `archived`)
        'archived_links': archived_links,
        # the links of videos removed or not playable (see `video`)
        'videos_not_playable': videos_not_playable,
        'links': [
            {
                **_link(
                    row.LinkCheck,
                    row.host_review,
                    documents.get(row.LinkCheck.url, []),
                    titles,
                ),
                'reviewed_by': _user(users, row.LinkCheck.reviewed_by),
                'archive': _archive(
                    row.LinkCheck, users, copies.get(row.LinkCheck.archive_url)
                ),
                'host_uncheckable': row.uncheckable,
                'hand_check_due': row.uncheckable
                and _is_hand_check_due(row.LinkCheck, now, row.host_review),
                # one of the new links (see `new`), whatever the list
                'new': row.LinkCheck.url in added_lately
                and row.LinkCheck.review is None
                and row.host_review != TRUSTED,
                # what the site of the video says of it, whatever the list
                'video': videos.get(row.LinkCheck.url),
            }
            for row in rows
        ],
    }


def _videos(urls):
    """Return what the sites say of the videos of some links: {url: video}."""
    # (linkcheck.video) a link that is not a video: left out; a video not
    # known yet: unchecked; an address not written as the texts store it (a
    # field, youtu.be/...) is no video, as in the list (video_key_sql): its
    # link is checked as any other (a missing YouTube video fails)
    refs = {
        url: ref
        for url in urls
        if (ref := parse_video(url)) and canonical_video(ref) == url
    }
    if not refs:
        return {}
    keys = {(ref.provider, ref.video_id) for ref in refs.values()}
    known = {
        (check.provider, check.video_id): check
        for check in DBSession.execute(
            select(VideoCheck).where(
                tuple_(VideoCheck.provider, VideoCheck.video_id).in_(keys)
            )
        ).scalars()
    }
    videos = {}
    for url, ref in refs.items():
        check = known.get((ref.provider, ref.video_id))
        playable = check is not None and check.status == v.OK
        videos[url] = {
            'provider': ref.provider,
            'video_id': ref.video_id,
            'status': check.status if check else v.UNCHECKED,
            'title': check.title if playable else None,
            'author_name': check.author_name if playable else None,
            'checked_at': _iso(check.checked_at) if check else None,
        }
    return videos


def _added_lately(urls, new_urls):
    """Return the URLs among some added lately by a contributor (see _new_urls)."""
    if not urls:
        return set()
    return set(
        DBSession.execute(
            select(new_urls.c.url).where(new_urls.c.url.in_(urls))
        ).scalars()
    )


def _is_hand_check_due(check, now, host_review=None):
    """Tell whether a link of a site the checker cannot read needs a hand check."""
    if check.review in (GONE, TAKEN_OVER) or host_review == TRUSTED:
        return False
    return check.reviewed_at is None or check.reviewed_at < now - HAND_CHECK_VALID


def _documents(urls):
    """Return the collaborative documents linking each URL: {url: [doc]}."""
    if not urls:
        return {}
    # when the link was last added to the document (any of its langs), and
    # by whom (None: before it was recorded)
    rows = DBSession.execute(
        select(
            ExternalLink.url,
            ExternalLink.document_id,
            Document.type,
            # the langs of its texts linking it, and its fields (`url`: the
            # site of a hut...) holding it
            array_agg(
                aggregate_order_by(ExternalLink.lang.distinct(), ExternalLink.lang)
            ).filter(ExternalLink.lang.isnot(None)),
            array_agg(
                aggregate_order_by(ExternalLink.field.distinct(), ExternalLink.field)
            ).filter(ExternalLink.field.isnot(None)),
            # the labels of the link in its texts, and whether a text writes
            # the address alone
            array_agg(
                aggregate_order_by(ExternalLink.label.distinct(), ExternalLink.label)
            ).filter(ExternalLink.label.isnot(None)),
            func.bool_or(ExternalLink.label.is_(None) & ExternalLink.field.is_(None)),
            func.max(ExternalLink.added_at),
            array_agg(
                aggregate_order_by(
                    ExternalLink.added_by,
                    ExternalLink.added_at.desc().nulls_last(),
                )
            )[1],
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
    for (
        url,
        document_id,
        document_type,
        langs,
        fields,
        labels,
        bare,
        added_at,
        added_by,
    ) in rows:
        documents.setdefault(url, []).append(
            {
                'document_id': document_id,
                'document_type': document_type,
                'langs': langs or [],
                'fields': fields or [],
                'labels': labels or [],
                # its labels that are the address of another site (a link half
                # updated, or deceptive: see linkcheck.labels)
                'other_site_labels': [
                    label for label in labels or [] if is_other_site_label(label, url)
                ],
                'bare': bool(bare),
                'added_at': _iso(added_at),
                'added_by': added_by,
            }
        )
    return documents


def _merged(documents):
    """Merge the entries of a same document (new dicts: not shared)."""
    # a document linking both a copy and its address: once, its langs,
    # fields and labels (other site ones too) together, the last addition
    merged = {}
    for document in documents:
        known = merged.get(document['document_id'])
        if known is None:
            merged[document['document_id']] = {
                **document,
                'langs': list(document['langs']),
                'fields': list(document['fields']),
                'labels': list(document['labels']),
                'other_site_labels': list(document['other_site_labels']),
            }
            continue
        # (each classified against its own address: the copy, the original)
        for key in ('langs', 'fields', 'labels', 'other_site_labels'):
            known[key] = sorted(set(known[key]) | set(document[key]))
        known['bare'] = known['bare'] or document['bare']
        if (document['added_at'] or '') > (known['added_at'] or ''):
            known['added_at'] = document['added_at']
            known['added_by'] = document['added_by']
    return list(merged.values())


def _iso(value):
    return value.isoformat() if value else None


def _copy_checks(rows):
    """Return the checks of the copies the texts link instead of links: {url: check}."""
    urls = [
        row.LinkCheck.archive_url
        for row in rows
        if row.LinkCheck.archive_review == ARCHIVE_VALIDATED
        and row.LinkCheck.archive_url
    ]
    if not urls:
        return {}
    return {
        check.url: check
        for check in DBSession.query(LinkCheck).filter(LinkCheck.url.in_(urls))
    }


def _archive(check, users, copy=None):
    """Return the archived copy proposed for a link and its decision, or None."""
    # None: never looked up; url None: no copy found (looked_up_at). copy: the
    # check of the copy the texts link (validated), None before the first one
    if check.archive_looked_up_at is None and check.archive_review is None:
        return None
    # import here: document_trash imports the views of the documents
    from c2corg_api.views.document_trash import _user

    return {
        'url': check.archive_url,
        'captured_at': _iso(check.archive_captured_at),
        'title': check.archive_title,
        'doubts': check.archive_doubts.split(',') if check.archive_doubts else [],
        'looked_up_at': _iso(check.archive_looked_up_at),
        'review': check.archive_review,
        'reviewed_at': _iso(check.archive_reviewed_at),
        'reviewed_by': _user(users, check.archive_reviewed_by),
        # whether the archive still shows the copy the texts link: dead, it
        # does not any more (to fix by hand)
        'copy_status': copy.status if copy else None,
        'copy_checked_at': _iso(copy.last_checked_at) if copy else None,
    }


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
        # by permanent redirections only (None: not known yet)
        'permanent': check.permanent,
        # it may be replaced by final_url in the texts (see linkcheck.replace)
        'replaceable': replace.can_replace(check),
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
    # &new=&archived=&video=&offset=&limit=
    validated = request.validated
    return list_external_links(
        _statuses(validated.get('status')),
        validated.get('host'),
        bool(validated.get('reviewed')),
        validated.get('offset') or 0,
        min(validated.get('limit') or LIMIT_DEFAULT, LIMIT_MAX),
        q=(validated.get('q') or '').strip() or None,
        hand=bool(validated.get('hand')),
        new=bool(validated.get('new')),
        archived=bool(validated.get('archived')),
        video=bool(validated.get('video')),
    )


# the marks of the links on a document page, for the moderators: not the
# page any more (red), doubtful (orange), of a site the checker cannot read
# to check by hand (again: grey), moved to an address to use (blue)
MARK_BROKEN = 'broken'
MARK_DOUBTFUL = 'doubtful'
MARK_HAND = 'hand'
MARK_MOVED = 'moved'


def link_mark(check, host_review, uncheckable=False, now=None):
    """Return the mark of a link on a document page (see MARK_*), else None."""
    # uncheckable: its host is one the checker cannot read (see `hand`)
    # as the To review list: a review does not clear a link that failed; an
    # offsite link needs one (or a trusted host)
    if check.review in (GONE, TAKEN_OVER) or check.status == DEAD:
        return MARK_BROKEN
    if check.status in (FAILING, PARKED) or (
        check.status == SUSPECT and check.review != GENUINE
    ):
        return MARK_DOUBTFUL
    if check.status == OFFSITE and check.review is None and host_review != TRUSTED:
        return MARK_DOUBTFUL
    if uncheckable and _is_hand_check_due(check, now or datetime.now(UTC), host_review):
        return MARK_HAND
    if replace.can_replace(check):
        return MARK_MOVED
    return None


def list_document_external_links(document_id, now=None):
    """Return the marked links to other sites of a collaborative document."""
    now = now or datetime.now(UTC)
    rows = DBSession.execute(
        select(
            LinkCheck,
            LinkHost.review.label('host_review'),
            func.coalesce(_uncheckable, False),
            array_agg(
                aggregate_order_by(ExternalLink.lang.distinct(), ExternalLink.lang)
            ).filter(ExternalLink.lang.isnot(None)),
            array_agg(
                aggregate_order_by(ExternalLink.field.distinct(), ExternalLink.field)
            ).filter(ExternalLink.field.isnot(None)),
        )
        .select_from(ExternalLink)
        .join(Document, Document.document_id == ExternalLink.document_id)
        .join(LinkCheck, LinkCheck.url == ExternalLink.url)
        .join(LinkHost, LinkHost.host == LinkCheck.host, isouter=True)
        .where(
            ExternalLink.document_id == document_id,
            Document.redirects_to.is_(None),
            collaborative(Document),
        )
        .group_by(LinkCheck.url, LinkHost.host)
        .order_by(LinkCheck.url)
    ).all()
    links = []
    for check, host_review, uncheckable, langs, fields in rows:
        mark = link_mark(check, host_review, uncheckable, now)
        if mark is None:
            continue
        links.append(
            {
                'url': check.url,
                'mark': mark,
                'status': check.status,
                'review': check.review,
                'error': check.error,
                'http_status': check.http_status,
                'final_url': check.final_url,
                'last_checked_at': _iso(check.last_checked_at),
                # the last hand check, or review (None: never)
                'reviewed_at': _iso(check.reviewed_at),
                'langs': langs or [],
                'fields': fields or [],
            }
        )
    return {'links': links}


def read_document_external_links(request):
    """List the links to other sites of a document that need a look (moderation)."""
    # GET /documents/external-links/{id}: the marks of its page; a document
    # not collaborative has none (its links are not checked)
    return list_document_external_links(request.validated['id'])


class LinkReviewSchema(Schema):
    url: Str(max_length=2000, min_length=1)
    # None: no review any more
    review: OneOf([GENUINE, GONE, TAKEN_OVER]) = None


class HostReviewSchema(Schema):
    host: Str(max_length=255, min_length=1)
    review: OneOf([TRUSTED]) = None


class RecheckSchema(Schema):
    url: Str(max_length=2000, min_length=1)


class ReplaceSchema(Schema):
    url: Str(max_length=2000, min_length=1)
    # the address the moderator saw: the link must still lead there
    new_url: Str(max_length=2000, min_length=1)
    # a temporary redirection (302, 307) accepted by the moderator
    temporary: Bool = False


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


# the comment of the new versions (200 characters at most)
REPLACE_COMMENT = 'Link moved: {old} -> {new}'
COMMENT_MAX = 200


def _comment(old, new):
    comment = REPLACE_COMMENT.format(old=old, new=new)
    if len(comment) <= COMMENT_MAX:
        return comment
    return comment[: COMMENT_MAX - 1] + '…'


def _replace_in_locale(locale, old, new, in_text=replace.replace_in_text):
    """Replace an address in the texts of a locale; whether it was replaced."""
    # only where the texts then link the new address instead of the old one,
    # the other links unchanged: else (an address written otherwise, escaped
    # in markdown...) the locale is left as it was, to edit by hand
    before = set(get_locale_references(locale)[2])
    originals = {}
    for key in markdown_keys(locale):
        value = getattr(locale, key)
        if isinstance(value, str) and old in value:
            replaced, count = in_text(value, old, new)
            if count:
                originals[key] = value
                setattr(locale, key, replaced)
    after = set(get_locale_references(locale)[2])
    if originals and after == (before - {old}) | {new}:
        return True
    for key, value in originals.items():
        setattr(locale, key, value)
    return False


def _replace_in_field(document, field, old, new):
    """Replace the address of a field of a document; whether it was replaced."""
    # only when it holds that address (as the UI links it: a bare domain is
    # https://) and the new one fits in the column; else left as it was, to
    # edit by hand
    column = getattr(type(document), field).property.columns[0]
    length = getattr(column.type, 'length', None)
    if field_url(getattr(document, field)) != old:
        return False
    if length is not None and len(new) > length:
        return False
    setattr(document, field, new)
    return True


def _replace_in_documents(
    old, new, user_id, in_text=replace.replace_in_text, comment=None
):
    """Replace an address in the collaborative documents; (changed, skipped)."""
    # the texts (by lang) and the address fields (the site of a hut...)
    rows = DBSession.execute(
        select(ExternalLink.document_id, ExternalLink.lang, ExternalLink.field)
        .join(Document, Document.document_id == ExternalLink.document_id)
        .where(
            ExternalLink.url == old,
            Document.redirects_to.is_(None),
            collaborative(Document),
        )
    ).all()
    langs = defaultdict(set)
    fields = defaultdict(set)
    for document_id, lang, field in rows:
        if field:
            fields[document_id].add(field)
        else:
            langs[document_id].add(lang)
    changed, skipped = [], []
    comment = comment or _comment(old, new)
    for document_id in sorted(set(langs) | set(fields)):
        document = DBSession.get(Document, document_id)
        old_versions = document.get_versions()
        for locale in document.locales:
            if locale.lang in langs[document_id] and not _replace_in_locale(
                locale, old, new, in_text
            ):
                skipped.append({'document_id': document_id, 'lang': locale.lang})
        for field in sorted(fields[document_id]):
            if not _replace_in_field(document, field, old, new):
                skipped.append({'document_id': document_id, 'field': field})
        DBSession.flush()
        update_types, changed_langs = document.get_update_type(old_versions)
        if update_types:
            update_version(document, user_id, comment, update_types, changed_langs)
            update_cache_version(document)
            changed.append(document_id)
    return changed, skipped


def _check_new_address(url, answer, now):
    """Record the check of the new address: the last answer of the redirections."""
    # checked now: credited at once, as the old address was (see linkcheck.rel)
    host = get_url_host(url)
    if DBSession.get(LinkHost, host) is None:
        DBSession.add(LinkHost(host=host))
    check = DBSession.get(LinkCheck, url)
    if check is None:
        check = LinkCheck(url=url, host=host, status=UNCHECKED, failures=0)
        DBSession.add(check)
    check.last_seen_at = now
    if host == wayback.ARCHIVE_HOST:
        # a copy of the archive: whether the archive shows it, checked apart
        # (checker.check_copies), not what it shows
        DBSession.flush()
        return
    page = Answer(
        url=url,
        urls=[url],
        statuses=[answer.http_status],
        http_status=answer.http_status,
        content_type=answer.content_type,
        text=answer.text,
        title=answer.title,
    )
    checker.apply(check, c.classify(url, page, check.first_title), page, now)
    DBSession.flush()


log = logging.getLogger(__name__)

# the time a replacement may spend on the site of the link (its robots.txt,
# the page, the same page over https), below the 50 s after which HAProxy
# gives up (a 504): past it, a refusal and no document changed, instead of
# a replacement done while the moderator is told it failed
REPLACE_BUDGET = 40
# a replacement slower than this is logged, with the time of each step
REPLACE_SLOW = 10

# the requests of the replacements to the sites, in threads, so that a
# replacement waits for them until its deadline only; one still running then
# ends by itself (fetch.TOTAL_TIMEOUT), its thread is free again
_SITE_REQUESTS = ThreadPoolExecutor(
    max_workers=4, thread_name_prefix='linkcheck-replace'
)


def _before(deadline, url, func, *args):
    """Return func(*args, deadline), run before the deadline; else a 400."""
    # func bounds its own requests by the deadline too: one that outlives its
    # caller would hold a thread of the pool (a running task is not cancelled)
    left = deadline - time.monotonic()
    if left <= 0:
        raise HTTPBadRequest(replace.TOO_SLOW)
    request = _SITE_REQUESTS.submit(func, *args, deadline)
    try:
        return request.result(timeout=left)
    except FutureTimeoutError as e:
        request.cancel()
        log.warning('replacement of %s: the site answers too slowly', url)
        raise HTTPBadRequest(replace.TOO_SLOW) from e


def _left(deadline):
    """Return the seconds left before a deadline, at least a little to try."""
    return max(0.1, deadline - time.monotonic())


def _fetch_robots(url, deadline):
    """Request the robots.txt of the site of a page."""
    return checker.fetch(checker.robots_url(url), timeout=_left(deadline))


def _fetch_page(url, deadline):
    """Request a page, then the same page over https (Answer.upgraded)."""
    answer = checker.fetch(url, timeout=_left(deadline))
    # the same page over https: its address to write (not waiting: one request)
    if deadline > time.monotonic():
        checker.https_upgrade(answer, pause=False, timeout=_left(deadline))
    return answer


@write(
    validators=[body_validator(ReplaceSchema), _validate_url],
    permission='moderator',
    json=True,
)
def replace_external_link(request):
    """Replace a link that moved by its new address in the texts that show it."""
    # `POST` `/documents/external-links/replace`
    # {'url': ..., 'new_url': ..., 'temporary': false}
    # The link is checked again first: still redirected permanently to
    # new_url (temporarily too with temporary: true), a page that answers.
    # The address reached now is used when it is the page the moderator saw
    # (another hop to https...); another page: a 400 whose second error
    # (final_url) gives it, to replace by once the moderator checked it.
    # Each document changed gets a new version by the moderator (undone as
    # any other).
    check = DBSession.get(LinkCheck, request.validated['url'])
    new_url = request.validated['new_url']
    if not replace.can_replace(check):
        raise HTTPBadRequest('this link cannot be replaced')
    host = DBSession.get(LinkHost, check.host)
    now = datetime.now(UTC)
    started = time.monotonic()
    deadline = started + REPLACE_BUDGET
    robots = None
    if checker.robots_due(host, now):
        robots = _before(deadline, check.url, _fetch_robots, check.url)
    allowed = checker.robots_read(host, check.url, robots, now)
    if allowed is None:
        raise HTTPBadRequest(replace.NO_ROBOTS)
    if not allowed:
        raise HTTPBadRequest(replace.NOT_ALLOWED)
    robots_at = time.monotonic()
    answer = _before(deadline, check.url, _fetch_page, check.url)
    page_at = time.monotonic()
    try:
        url = replace.new_address(check, answer, request.validated['temporary'])
    except ValueError as e:
        raise HTTPBadRequest(str(e)) from e
    if url != new_url and not replace.same_page(url, new_url):
        # the address reached now, for the moderator to check and confirm
        request.errors.add('body', 'new_url', replace.ELSEWHERE)
        request.errors.add('body', 'final_url', url)
        return None
    changed, skipped = _replace_in_documents(
        check.url, url, request.authenticated_userid
    )
    credited = rel.credited_urls(DBSession, [url], now)
    _check_new_address(url, answer, now)
    # the other documents linking it already (outings...): rendered again
    rel.invalidate(DBSession, credited ^ rel.credited_urls(DBSession, [url], now))
    if changed:
        notify_es_syncer(request.registry.queue_config)
    done_at = time.monotonic()
    if done_at - started > REPLACE_SLOW:
        log.warning(
            'slow replacement of %s: robots.txt %.1f s, page %.1f s, documents %.1f s',
            check.url,
            robots_at - started,
            page_at - robots_at,
            done_at - page_at,
        )
    return {
        'url': check.url,
        'new_url': url,
        'documents': changed,
        'skipped': skipped,
    }


# what a moderator does with the archived copy of a link
ARCHIVE_USE = 'use'
ARCHIVE_REFUSE = 'refuse'
ARCHIVE_CANCEL = 'cancel'

ARCHIVE_COMMENT = 'Link archived: {old} -> {new}'
UNARCHIVE_COMMENT = 'Link no longer archived: {old} -> {new}'


class ArchiveSchema(Schema):
    url: Str(max_length=2000, min_length=1)
    # use: the texts link the copy (archive_url: the one proposed, or another
    # copy of the page chosen by the moderator); refuse: no copy usable;
    # cancel: no decision any more (the texts link the address again)
    action: OneOf([ARCHIVE_USE, ARCHIVE_REFUSE, ARCHIVE_CANCEL])
    archive_url: Str(max_length=2100, min_length=1) = None


def _copy_of(check, copy):
    """Check that an address is a copy of the archive of the link; its capture time."""
    match = wayback.COPY_RE.match(copy or '')
    if not match or not replace.same_page(match.group(2), check.url):
        raise HTTPBadRequest('not a copy of this link in the Wayback Machine')
    try:
        return wayback.copy_time(match.group(1))
    except ValueError as e:
        raise HTTPBadRequest('not a copy of this link in the Wayback Machine') from e


def _comment_as(template, old, new):
    comment = template.format(old=old, new=new)
    return comment if len(comment) <= COMMENT_MAX else comment[: COMMENT_MAX - 1] + '…'


def _archive_decision(check, review, user_id, now):
    check.archive_review = review
    check.archive_reviewed_by = user_id if review else None
    check.archive_reviewed_at = now if review else None


def _use_copy(check, copy, user_id, now):
    """Make the texts link a copy; (changed, skipped)."""
    # the proposed copy, or another one the moderator chose: its title and
    # doubts are not known then. A copy already used: the texts link the new
    # one instead.
    captured_at = _copy_of(check, copy)
    used = check.archive_url if check.archive_review == ARCHIVE_VALIDATED else None
    changed, skipped = [], []
    if used and used != copy:
        changed, skipped = _replace_in_documents(
            used, copy, user_id, comment=_comment_as(ARCHIVE_COMMENT, used, copy)
        )
    # the address itself, where texts still link it
    more, more_skipped = _replace_in_documents(
        check.url,
        copy,
        user_id,
        in_text=replace.archive_in_text,
        comment=_comment_as(ARCHIVE_COMMENT, check.url, copy),
    )
    if copy != check.archive_url:
        check.archive_url = copy
        check.archive_captured_at = captured_at
        check.archive_title = None
        check.archive_doubts = None
    _archive_decision(check, ARCHIVE_VALIDATED, user_id, now)
    return sorted(set(changed) | set(more)), skipped + more_skipped


def _cancel_copy(check, user_id):
    """Make the texts link the address again instead of its copy; (changed, skipped)."""
    if check.archive_review != ARCHIVE_VALIDATED or not check.archive_url:
        return [], []
    return _replace_in_documents(
        check.archive_url,
        check.url,
        user_id,
        in_text=replace.unarchive_in_text,
        comment=_comment_as(UNARCHIVE_COMMENT, check.archive_url, check.url),
    )


@write(
    validators=[body_validator(ArchiveSchema), _validate_url],
    permission='moderator',
    json=True,
)
def archive_external_link(request):
    """Decide on the archived copy of a link: use it in the texts, refuse it, undo."""
    # `POST` `/documents/external-links/archive`
    # {'url': ..., 'action': 'use' | 'refuse' | 'cancel', 'archive_url': ...}
    # use: the texts of the collaborative documents link the copy (the label
    # stays; an address written alone becomes [address](copy)), each document
    # changed gets a new version by the moderator; another copy than the one
    # used: the texts link it instead. refuse: no copy is usable (the link
    # stays to fix by hand). cancel: the texts link the address again.
    check = DBSession.get(LinkCheck, request.validated['url'])
    action = request.validated['action']
    user_id = request.authenticated_userid
    now = datetime.now(UTC)
    changed, skipped = [], []
    if action == ARCHIVE_USE:
        copy = request.validated.get('archive_url') or check.archive_url
        if not copy:
            raise HTTPBadRequest('no copy of this link')
        changed, skipped = _use_copy(check, copy, user_id, now)
    elif action == ARCHIVE_REFUSE:
        if check.archive_review == ARCHIVE_VALIDATED:
            raise HTTPBadRequest('the texts link the copy: cancel first')
        _archive_decision(check, ARCHIVE_REFUSED, user_id, now)
    else:
        changed, skipped = _cancel_copy(check, user_id)
        _archive_decision(check, None, user_id, now)
    DBSession.flush()
    if changed:
        # the texts changed: the documents are indexed again (new versions)
        notify_es_syncer(request.registry.queue_config)
    return {
        'url': check.url,
        'archive': _archive(check, _users_of([check.archive_reviewed_by])),
        'documents': changed,
        'skipped': skipped,
    }


# their answers, for the OpenAPI document (web.openapi.document_responses)
archive_external_link.response_schema = ArchiveDecision
review_external_link.response_schema = LinkReview
review_external_host.response_schema = HostReview
recheck_external_link.response_schema = LinkRecheck
replace_external_link.response_schema = LinkReplaced


def _users_of(ids):
    # import here: document_trash imports the views of the documents
    from c2corg_api.views.document_trash import _users

    return _users([i for i in ids if i is not None])
