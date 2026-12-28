import time
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from c2corg_api.linkcheck import checker
from c2corg_api.linkcheck import fetch as f
from c2corg_api.models.cache_version import CacheVersion
from c2corg_api.models.document_history import DocumentVersion
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.tests.views.test_external_links_tab import (
    _check,
    _list,
    _post,
    _urls,
    _write,
)
from c2corg_api.views import external_links

OLD = 'http://moved.example/old'
NEW = 'https://moved.example/new'


def _answer(statuses, urls, title='Topo'):
    return f.Answer(
        url=urls[0],
        urls=urls,
        statuses=statuses,
        http_status=statuses[-1],
        content_type='text/html',
        title=title,
    )


@pytest.fixture
def moved(session, docs, monkeypatch):  # noqa: F811
    """A link that moved, in a route, a waypoint and an outing."""
    _write(session, docs.route1, f'[m]({OLD}) et {OLD}/sub, {OLD}.')
    _write(session, docs.waypoint1, f'<{OLD}>')
    _write(session, docs.outing1, f'[m]({OLD})')
    _check(session, OLD, 'moved', final_url=NEW, first_title='Topo')
    host = session.get(LinkHost, 'moved.example')
    host.robots_fetched_at = datetime.now(UTC)
    session.flush()
    answers = {OLD: _answer([301, 200], [OLD, NEW])}
    monkeypatch.setattr(
        checker,
        'fetch',
        lambda url, read_body=True, timeout=None: (
            answers.get(url) or f.Answer(url=url, error='dns')
        ),
    )
    return answers


def _versions(session, document):
    return (
        session.execute(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document.document_id)
            .order_by(DocumentVersion.id)
        )
        .scalars()
        .all()
    )


def _cache_version(session, document):
    return session.get(CacheVersion, document.document_id).version


def test_replace(client, session, docs, moved, user_ids):  # noqa: F811
    before = len(_versions(session, docs.route1))
    cache = _cache_version(session, docs.route1)
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW}).json
    assert body == {
        'url': OLD,
        'new_url': NEW,
        'documents': sorted([docs.route1.document_id, docs.waypoint1.document_id]),
        'skipped': [],
    }
    session.expire_all()
    # the address written whole only, in the collaborative documents only
    assert docs.route1.locales[0].description == f'[m]({NEW}) et {OLD}/sub, {NEW}.'
    assert docs.waypoint1.locales[0].description == f'<{NEW}>'
    assert docs.outing1.locales[0].description == f'[m]({OLD})'
    # a new version by the moderator
    versions = _versions(session, docs.route1)
    assert len(versions) == before + 1
    meta = versions[-1].history_metadata
    assert meta.user_id == user_ids['moderator']
    assert meta.comment == f'Link moved: {OLD} -> {NEW}'
    assert _cache_version(session, docs.route1) > cache
    # the links of the texts (the other address, written alone, too), the new
    # address checked: fine, credited
    urls = session.execute(
        select(ExternalLink.url).where(
            ExternalLink.document_id == docs.route1.document_id
        )
    ).scalars()
    assert set(urls) == {NEW, f'{OLD}/sub'}
    check = session.get(LinkCheck, NEW)
    assert (check.status, check.last_title, check.final_url) == ('ok', 'Topo', None)
    assert check.last_ok_at is not None
    assert session.get(LinkHost, 'moved.example') is not None
    # the old address no longer listed
    assert OLD not in _urls(_list(client, '?status=moved').json)


def test_replace_listed_replaceable(client, moved):
    link = next(
        link
        for link in _list(client, '?status=moved').json['links']
        if link['url'] == OLD
    )
    assert link['replaceable'] is True
    # not checked again since the column was added: not known
    assert link['permanent'] is None


def test_replace_temporary_confirmed(client, session, docs, moved):  # noqa: F811
    moved[OLD] = _answer([302, 200], [OLD, NEW])
    _post(client, 'replace', {'url': OLD, 'new_url': NEW}, status=400)
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW, 'temporary': True})
    assert body.json['documents'] == sorted(
        [docs.route1.document_id, docs.waypoint1.document_id]
    )
    session.expire_all()
    assert docs.waypoint1.locales[0].description == f'<{NEW}>'


def test_replace_another_site_genuine(client, session, docs, moved):  # noqa: F811
    other = 'https://other.example/topo'
    check = session.get(LinkCheck, OLD)
    check.status, check.review, check.final_url = 'offsite', 'genuine', other
    session.flush()
    moved[OLD] = _answer([308, 200], [OLD, other])
    body = _post(client, 'replace', {'url': OLD, 'new_url': other}).json
    assert body['new_url'] == other
    session.expire_all()
    assert session.get(LinkHost, 'other.example') is not None
    assert session.get(LinkCheck, other).status == 'ok'


def test_replace_skips_a_text_written_otherwise(client, session, docs, monkeypatch):  # noqa: F811
    old = 'http://moved.example/a_b'
    # the address of the link is http://moved.example/a_b, written escaped
    _write(session, docs.route1, '[m](http://moved.example/a\\_b)')
    _check(session, old, 'moved', final_url=NEW)
    session.get(LinkHost, 'moved.example').robots_fetched_at = datetime.now(UTC)
    session.flush()
    answer = _answer([301, 200], [old, NEW])
    monkeypatch.setattr(
        checker, 'fetch', lambda url, read_body=True, timeout=None: answer
    )
    body = _post(client, 'replace', {'url': old, 'new_url': NEW}).json
    assert body['documents'] == []
    assert body['skipped'] == [{'document_id': docs.route1.document_id, 'lang': 'en'}]
    session.expire_all()
    assert docs.route1.locales[0].description == '[m](http://moved.example/a\\_b)'


@pytest.mark.parametrize(
    ('answer', 'new_url', 'error'),
    [
        (_answer([302, 200], [OLD, NEW]), NEW, 'redirected temporarily'),
        (_answer([301, 404], [OLD, NEW]), NEW, 'does not answer'),
        (_answer([200], [OLD]), NEW, 'not redirected any more'),
        (
            _answer([301, 200], [OLD, 'https://moved.example/newer']),
            NEW,
            'now leads to another address',
        ),
    ],
)
def test_replace_refused(client, session, docs, moved, answer, new_url, error):  # noqa: F811
    moved[OLD] = answer
    body = _post(client, 'replace', {'url': OLD, 'new_url': new_url}, status=400).json
    assert error in str(body)
    session.expire_all()
    assert docs.route1.locales[0].description == f'[m]({OLD}) et {OLD}/sub, {OLD}.'


def test_replace_same_page_elsewhere(client, session, docs, moved):  # noqa: F811
    # redirected once more since the check, to the same page (www. and
    # https): replaced by the address reached now, without asking again
    newer = 'https://www.moved.example/new/'
    moved[OLD] = _answer([301, 301, 200], [OLD, NEW, newer])
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW}).json
    assert body['new_url'] == newer
    session.expire_all()
    assert docs.route1.locales[0].description == (
        f'[m]({newer}) et {OLD}/sub, {newer}.'
    )


def test_replace_elsewhere_gives_the_address(client, session, docs, moved):  # noqa: F811
    # redirected to another page since the check: the address reached now,
    # for the moderator to confirm, then replaced by it
    newer = 'https://moved.example/newer'
    moved[OLD] = _answer([301, 301, 200], [OLD, NEW, newer])
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW}, status=400).json
    assert body['errors'] == [
        {
            'location': 'body',
            'name': 'new_url',
            'description': 'the link now leads to another address',
        },
        {'location': 'body', 'name': 'final_url', 'description': newer},
    ]
    session.expire_all()
    assert docs.route1.locales[0].description == f'[m]({OLD}) et {OLD}/sub, {OLD}.'
    body = _post(client, 'replace', {'url': OLD, 'new_url': newer}).json
    assert body['new_url'] == newer


def test_replace_malformed_new_url(client, session, docs, moved):  # noqa: F811
    # an address that cannot be read: refused as another address, no 500
    body = _post(client, 'replace', {'url': OLD, 'new_url': 'http://['}, status=400)
    assert 'now leads to another address' in str(body.json)
    session.expire_all()
    assert docs.route1.locales[0].description == f'[m]({OLD}) et {OLD}/sub, {OLD}.'


def test_replace_not_replaceable(client, session, moved):
    session.get(LinkCheck, OLD).status = 'failing'
    session.flush()
    _post(client, 'replace', {'url': OLD, 'new_url': NEW}, status=400)
    _post(
        client,
        'replace',
        {'url': 'http://unknown.example/', 'new_url': NEW},
        status=400,
    )


def test_replace_robots(client, session, moved):
    session.get(LinkHost, 'moved.example').robots_txt = 'User-agent: *\nDisallow: /'
    session.flush()
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW}, status=400).json
    assert 'refuses the link checker' in str(body)


def test_replace_robots_read_again(client, session, moved):
    # a robots.txt read more than a week ago: requested again
    host = session.get(LinkHost, 'moved.example')
    host.robots_fetched_at = None
    session.flush()
    moved['http://moved.example/robots.txt'] = f.Answer(
        url='http://moved.example/robots.txt',
        urls=['http://moved.example/robots.txt'],
        statuses=[200],
        http_status=200,
        content_type='text/plain',
        text='User-agent: *\nDisallow: /',
    )
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW}, status=400).json
    assert 'refuses the link checker' in str(body)


def test_replace_too_slow(client, session, docs, moved, monkeypatch):  # noqa: F811
    # a site slower than the time given to a replacement: refused before
    # HAProxy gives up, no document changed
    monkeypatch.setattr(external_links, 'REPLACE_BUDGET', 0.2)

    def slow(url, read_body=True, timeout=None):
        time.sleep(1)
        return moved[OLD]

    monkeypatch.setattr(checker, 'fetch', slow)
    body = _post(client, 'replace', {'url': OLD, 'new_url': NEW}, status=400).json
    assert 'answers too slowly' in str(body)
    session.expire_all()
    assert docs.route1.locales[0].description == f'[m]({OLD}) et {OLD}/sub, {OLD}.'


def test_replace_requests_within_budget(client, docs, moved, monkeypatch):  # noqa: F811
    # each request to the site ends with the time left: none holds a thread
    # of the pool after the replacement gave up
    timeouts = []

    def fetch(url, read_body=True, timeout=None):
        timeouts.append(timeout)
        return moved[OLD]

    monkeypatch.setattr(checker, 'fetch', fetch)
    _post(client, 'replace', {'url': OLD, 'new_url': NEW})
    assert timeouts
    assert all(0 < t <= external_links.REPLACE_BUDGET for t in timeouts)


def test_replace_reserved_to_the_moderators(client, moved):
    _post(
        client,
        'replace',
        {'url': OLD, 'new_url': NEW},
        username='contributor',
        status=403,
    )
