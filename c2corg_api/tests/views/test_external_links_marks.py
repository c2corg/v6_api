from datetime import UTC, datetime, timedelta

import pytest

from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.tests import auth_headers
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.tests.views.test_external_links_tab import (  # noqa: F401
    _check,
    _uncheckable_links,
    links,
)
from c2corg_api.views.external_links import link_mark
from c2corg_api.views.markdown import update_field_links


def _marks(client, document_id, username='moderator', status=200):
    return client.get(
        f'/documents/external-links/{document_id}',
        headers=auth_headers(username=username),
        status=status,
    )


@pytest.mark.parametrize(
    ('status', 'review', 'host_review', 'final_url', 'mark'),
    [
        ('dead', None, None, None, 'broken'),
        # a review does not clear a dead link
        ('dead', 'genuine', None, None, 'broken'),
        ('ok', 'gone', None, None, 'broken'),
        ('suspect', 'taken_over', None, None, 'broken'),
        ('failing', None, None, None, 'doubtful'),
        ('failing', 'genuine', 'trusted', None, 'doubtful'),
        ('parked', None, None, None, 'doubtful'),
        ('suspect', None, None, None, 'doubtful'),
        ('suspect', 'genuine', None, None, None),
        ('offsite', None, None, 'https://b.example/', 'doubtful'),
        ('offsite', None, 'trusted', None, None),
        # reviewed genuine: to replace by the address it leads to
        ('offsite', 'genuine', None, 'https://b.example/', 'moved'),
        ('moved', None, None, 'https://a.example/new', 'moved'),
        # http -> https
        ('ok', None, None, 'https://a.example/', 'moved'),
        ('ok', None, None, None, None),
        ('blocked', None, None, None, None),
        ('unchecked', None, None, None, None),
    ],
)
def test_link_mark(status, review, host_review, final_url, mark):
    check = LinkCheck(
        url='http://a.example/', status=status, review=review, final_url=final_url
    )
    assert link_mark(check, host_review) == mark


NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ('status', 'review', 'reviewed_at', 'mark'),
    [
        # never checked by hand, or more than a year ago
        ('blocked', None, None, 'hand'),
        ('blocked', 'genuine', NOW - timedelta(days=400), 'hand'),
        ('unchecked', None, None, 'hand'),
        # checked by hand lately
        ('blocked', 'genuine', NOW - timedelta(days=30), None),
        # what the checker or a review says first
        ('dead', None, None, 'broken'),
        ('blocked', 'gone', NOW - timedelta(days=400), 'broken'),
        ('failing', None, None, 'doubtful'),
    ],
)
def test_link_mark_hand(status, review, reviewed_at, mark):
    check = LinkCheck(
        url='http://a.example/', status=status, review=review, reviewed_at=reviewed_at
    )
    assert link_mark(check, None, True, NOW) == mark
    # a site the checker reads: no hand check
    if mark == 'hand':
        assert link_mark(check, None, False, NOW) is None


def test_document_marks_hand(client, session, docs, links):  # noqa: F811
    _uncheckable_links(session, docs)
    # one checked by hand lately
    check = session.get(LinkCheck, 'http://gallica.example/2')
    check.review = 'genuine'
    check.reviewed_at = datetime.now(UTC) - timedelta(days=30)
    session.flush()
    body = _marks(client, docs.waypoint1.document_id).json
    assert [(link['url'], link['mark']) for link in body['links']] == [
        ('http://dead.example/a', 'broken'),
        ('http://gallica.example/1', 'hand'),
    ]
    assert body['links'][1]['reviewed_at'] is None


def test_document_marks_trusted_host_no_hand(client, session, docs, links):  # noqa: F811
    _uncheckable_links(session, docs)
    session.get(LinkHost, 'gallica.example').review = 'trusted'
    session.flush()
    body = _marks(client, docs.waypoint1.document_id).json
    assert [(link['url'], link['mark']) for link in body['links']] == [
        ('http://dead.example/a', 'broken'),
    ]


def test_document_marks(client, docs, links):  # noqa: F811
    body = _marks(client, docs.route1.document_id).json
    assert [(link['url'], link['mark']) for link in body['links']] == [
        ('http://dead.example/a', 'broken'),
        ('http://moved.example/old', 'moved'),
        ('http://parked.example/', 'doubtful'),
        ('http://taken.example/', 'broken'),
    ]
    dead, moved = body['links'][:2]
    assert dead['status'] == 'dead'
    assert dead['error'] == 'dns'
    assert dead['langs'] == [docs.route1.locales[0].lang]
    assert dead['fields'] == []
    assert moved['final_url'] == 'http://moved.example/new'


def test_document_marks_other_documents(client, session, docs, links):  # noqa: F811
    # the same link, in another document
    body = _marks(client, docs.waypoint1.document_id).json
    assert [link['url'] for link in body['links']] == ['http://dead.example/a']
    # an outing is not collaborative: its links are not checked
    assert _marks(client, docs.outing1.document_id).json == {'links': []}
    # a document without links, or none
    assert _marks(client, docs.route2.document_id).json == {'links': []}
    assert _marks(client, 999999).json == {'links': []}


def test_document_marks_field(client, session, docs, links):  # noqa: F811
    # the site of a book
    book = docs.book1
    book.url = 'http://book.example/'
    session.flush()
    update_field_links([book])
    session.flush()
    _check(session, 'http://book.example/', 'dead')
    assert _marks(client, book.document_id).json['links'] == [
        {
            'url': 'http://book.example/',
            'mark': 'broken',
            'status': 'dead',
            'review': None,
            'error': None,
            'http_status': None,
            'final_url': None,
            'last_checked_at': '2026-11-27T12:00:00+00:00',
            'reviewed_at': None,
            'langs': [],
            'fields': ['url'],
        }
    ]


def test_document_marks_reserved_to_the_moderators(client, docs, links):  # noqa: F811
    _marks(client, docs.route1.document_id, username='contributor', status=403)
    client.get(f'/documents/external-links/{docs.route1.document_id}', status=403)
