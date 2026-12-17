"""The archived copies of the links whose page is gone (Wayback Machine)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from c2corg_api.linkcheck import rel
from c2corg_api.linkcheck.fetch import Answer
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import LinkCheck
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.tests.views.test_external_links_tab import (
    _check,
    _list,
    _post,
    _urls,
    _write,
)
from c2corg_api.views.external_links import _check_new_address

OLD = 'http://topo.example/voie'
COPY = 'https://web.archive.org/web/20111117113400/http://topo.example/voie'
OTHER = 'https://web.archive.org/web/20090101000000/https://topo.example/voie'
LOOKED_UP = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture
def dead(session, docs):  # noqa: F811
    """A dead link in a route (with a label, and alone), a waypoint and an outing."""
    _write(session, docs.route1, f'Le [topo]({OLD}) ou {OLD}.')
    _write(session, docs.waypoint1, f'<{OLD}>')
    _write(session, docs.outing1, f'[topo]({OLD})')
    _check(
        session,
        OLD,
        'dead',
        failures=3,
        archive_url=COPY,
        archive_captured_at=datetime(2011, 11, 17, 11, 34, tzinfo=UTC),
        archive_title='Topo de la voie',
        archive_doubts='home',
        archive_looked_up_at=LOOKED_UP,
    )
    return docs


def _texts(session, docs):  # noqa: F811
    session.expire_all()
    return [
        session.get(type(d), d.document_id).locales[0].description
        for d in (docs.route1, docs.waypoint1, docs.outing1)
    ]


def _archive(client, action, archive_url=None, **kwargs):
    body = {'url': OLD, 'action': action}
    if archive_url:
        body['archive_url'] = archive_url
    return _post(client, 'archive', body, **kwargs)


def test_proposed_in_the_list(client, dead):
    link = next(link for link in _list(client).json['links'] if link['url'] == OLD)
    assert link['archive'] == {
        'url': COPY,
        'captured_at': '2011-11-17T11:34:00+00:00',
        'title': 'Topo de la voie',
        'doubts': ['home'],
        'looked_up_at': LOOKED_UP.isoformat(),
        'review': None,
        'reviewed_at': None,
        'reviewed_by': None,
        'copy_status': None,
        'copy_checked_at': None,
    }


def test_use(client, session, dead, user_ids):
    answer = _archive(client, 'use').json
    assert sorted(answer['documents']) == sorted(
        [dead.route1.document_id, dead.waypoint1.document_id]
    )
    assert answer['skipped'] == []
    assert answer['archive']['review'] == 'validated'
    assert answer['archive']['reviewed_by']['user_id'] == user_ids['moderator']

    # the label stays; an address alone becomes [address](copy); not the
    # texts of the outings (not checked)
    assert _texts(session, dead) == [
        f'Le [topo]({COPY}) ou [{OLD}]({COPY}).',
        f'[{OLD}]({COPY})',
        f'[topo]({OLD})',
    ]
    # a version by the moderator
    comments = session.execute(
        select(HistoryMetaData.comment)
        .join(
            DocumentVersion, DocumentVersion.history_metadata_id == HistoryMetaData.id
        )
        .where(DocumentVersion.document_id == dead.route1.document_id)
    ).scalars()
    assert f'Link archived: {OLD} -> {COPY}' in list(comments)
    # the copy is linked now, not credited (as Wikipedia)
    assert (
        session.execute(
            select(ExternalLink.document_id).where(ExternalLink.url == COPY)
        )
        .scalars()
        .all()
    )
    assert rel.credited_urls(session, [COPY], datetime.now(UTC)) == set()

    # not to review any more: in the archived ones, with the documents
    # linking the copy
    assert OLD not in _urls(_list(client).json)
    body = _list(client, '?archived=true').json
    assert (body['archived_links'], _urls(body)) == (1, [OLD])
    assert {d['document_id'] for d in body['links'][0]['documents']} == {
        dead.route1.document_id,
        dead.waypoint1.document_id,
    }


def test_archived_copy_status(client, session, dead):
    _archive(client, 'use')
    archive = _list(client, '?archived=true').json['links'][0]['archive']
    assert (archive['copy_status'], archive['copy_checked_at']) == (None, None)
    # the archive no longer shows it: dead, to fix by hand
    _check(session, COPY, 'dead', failures=3)
    archive = _list(client, '?archived=true').json['links'][0]['archive']
    assert archive['copy_status'] == 'dead'
    assert archive['copy_checked_at'] is not None
    # listed to review as any dead link
    assert COPY in _urls(_list(client).json)


def test_use_another_copy_then_cancel(client, session, dead):
    _archive(client, 'use')
    answer = _archive(client, 'use', OTHER).json
    assert answer['archive']['url'] == OTHER
    assert answer['archive']['captured_at'] == '2009-01-01T00:00:00+00:00'
    # chosen by the moderator: its title and doubts are not known
    assert (answer['archive']['title'], answer['archive']['doubts']) == (None, [])
    assert _texts(session, dead)[:2] == [
        f'Le [topo]({OTHER}) ou [{OLD}]({OTHER}).',
        f'[{OLD}]({OTHER})',
    ]

    answer = _archive(client, 'cancel').json
    assert answer['archive']['review'] is None
    assert _texts(session, dead)[:2] == [f'Le [topo]({OLD}) ou {OLD}.', OLD]
    assert OLD in _urls(_list(client).json)


@pytest.mark.parametrize(
    'copy',
    [
        # another page, another site, not a copy, a wrong date
        'https://web.archive.org/web/20111117113400/http://topo.example/autre',
        'https://web.archive.org/web/20111117113400/http://other.example/voie',
        'https://archive.ph/abcd',
        'https://web.archive.org/web/20111317113400/http://topo.example/voie',
    ],
)
def test_not_a_copy_of_the_link(client, dead, copy):
    _archive(client, 'use', copy, status=400)


def test_refuse(client, session, dead):
    answer = _archive(client, 'refuse').json
    assert answer['archive']['review'] == 'refused'
    assert answer['documents'] == []
    # the link stays to fix by hand
    assert OLD in _urls(_list(client).json)
    assert _texts(session, dead)[0] == f'Le [topo]({OLD}) ou {OLD}.'

    # no decision any more
    assert _archive(client, 'cancel').json['archive']['review'] is None


def test_refuse_a_copy_in_use(client, dead):
    _archive(client, 'use')
    _archive(client, 'refuse', status=400)


def test_moderators_only(client, dead):
    _archive(client, 'use', username='contributor', status=403)


def test_no_copy(client, session, dead):
    session.get(LinkCheck, OLD).archive_url = None
    session.flush()
    _archive(client, 'use', status=400)
    link = next(link for link in _list(client).json['links'] if link['url'] == OLD)
    assert (link['archive']['url'], link['archive']['looked_up_at']) == (
        None,
        LOOKED_UP.isoformat(),
    )


def test_copies_not_credited_when_rendered(client, session, dead):
    _archive(client, 'use')
    route = dead.route1
    cooked = client.get(
        f'/routes/{route.document_id}?cook={route.locales[0].lang}', status=200
    ).json['cooked']['description']
    assert f'href="{COPY}"' in cooked
    assert 'rel="nofollow ugc"' in cooked


def test_archived_document_once(client, session, dead):
    _archive(client, 'use')
    # the address written again next to its copy, and a second link (other
    # scheme) using the same copy: each document once, its langs together
    session.expire_all()
    _write(session, dead.route1, f'[topo]({COPY}) et {OLD}')
    https = OLD.replace('http:', 'https:')
    _check(session, https, 'dead', archive_url=COPY, archive_review='validated')
    _write(session, dead.waypoint1, f'[a]({COPY}) [b]({https})')
    links = {
        link['url']: link for link in _list(client, '?archived=true').json['links']
    }
    for url in (OLD, https):
        ids = [d['document_id'] for d in links[url]['documents']]
        assert len(ids) == len(set(ids))
    route = next(
        d
        for d in links[OLD]['documents']
        if d['document_id'] == dead.route1.document_id
    )
    assert route['langs'] == [dead.route1.locales[0].lang]
    assert links[OLD]['documents_count'] == 2


def test_archived_merge_keeps_other_site_labels(client, session, dead):
    _archive(client, 'use')
    session.expire_all()
    # the copy and the address in one document, the address labelled with
    # another site
    _write(session, dead.route1, f'[topo]({COPY}) [trusted.org]({OLD})')
    links = {
        link['url']: link for link in _list(client, '?archived=true').json['links']
    }
    route = next(
        d
        for d in links[OLD]['documents']
        if d['document_id'] == dead.route1.document_id
    )
    assert route['other_site_labels'] == ['trusted.org']
    assert route['labels'] == ['topo', 'trusted.org']


def test_replaced_by_a_copy_checked_apart(session):
    # a link sent to its copy by its site, replaced: the copy stays to check
    # as a copy (whether the archive shows it), not by what it shows
    answer = Answer(url=COPY, urls=[COPY], http_status=200, title='Poker en ligne')
    _check_new_address(COPY, answer, LOOKED_UP)
    check = session.get(LinkCheck, COPY)
    assert (check.status, check.last_checked_at) == ('unchecked', None)
