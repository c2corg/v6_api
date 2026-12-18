from datetime import UTC, datetime, timedelta

import pytest

from c2corg_api.linkcheck import rel
from c2corg_api.linkcheck.checker import HOST_BACKOFF_AFTER, RECHECK_AT
from c2corg_api.models import DBSession
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.tests import auth_headers
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.external_links import STATUS_ORDER
from c2corg_api.views.markdown import update_text_references

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


def _write(session, document, text):
    locale = document.locales[0]
    locale.description = text
    session.flush()
    update_text_references([locale])
    session.flush()


def _check(session, url, status, **kwargs):
    host = url.split('/')[2]
    if DBSession.get(LinkHost, host) is None:
        session.add(LinkHost(host=host, review=kwargs.pop('host_review', None)))
    session.add(
        LinkCheck(
            url=url,
            host=host,
            status=status,
            failures=kwargs.pop('failures', 0),
            last_seen_at=NOW,
            last_checked_at=NOW,
            **kwargs,
        )
    )
    session.flush()


def _list(client, query='', username='moderator', status=200):
    return client.get(
        '/documents/external-links' + query,
        headers=auth_headers(username=username),
        status=status,
    )


def _post(client, path, body, username='moderator', status=200):
    return client.post_json(
        '/documents/external-links/' + path,
        body,
        headers=auth_headers(username=username),
        status=status,
    )


def _urls(body):
    return [link['url'] for link in body['links']]


@pytest.fixture
def links(session, docs):  # noqa: F811
    """Links of a route and a waypoint checked, and one of an outing."""
    _write(
        session,
        docs.route1,
        '[d](http://dead.example/a) [p](http://parked.example/) '
        '[o](http://ok.example/) [m](http://moved.example/old) '
        '[g](http://genuine.example/x) [t](http://trusted.example/y) '
        '[s](http://taken.example/)',
    )
    _write(session, docs.waypoint1, '[d](http://dead.example/a)')
    _write(session, docs.outing1, '[x](http://outing.example/)')
    _check(session, 'http://dead.example/a', 'dead', failures=3, error='dns')
    _check(session, 'http://parked.example/', 'parked', last_title='parked.example')
    _check(session, 'http://ok.example/', 'ok')
    _check(
        session,
        'http://moved.example/old',
        'moved',
        final_url='http://moved.example/new',
    )
    _check(session, 'http://genuine.example/x', 'offsite', review='genuine')
    _check(session, 'http://trusted.example/y', 'blocked', host_review='trusted')
    _check(session, 'http://taken.example/', 'suspect', review='taken_over')
    # an outing is not collaborative: never listed
    _check(session, 'http://outing.example/', 'dead')
    return docs


def test_list_needing_a_look(client, links):
    body = _list(client).json
    # by host; a link taken over stays until removed
    assert _urls(body) == [
        'http://dead.example/a',
        'http://parked.example/',
        'http://taken.example/',
    ]
    assert body['total'] == 3
    assert body['counts'] == {
        'gone': 0,
        'dead': 1,
        'failing': 0,
        'parked': 1,
        'suspect': 1,
        'offsite': 0,
        'moved': 1,
        'blocked': 0,
        'ok': 1,
        'unchecked': 0,
    }
    dead = body['links'][0]
    assert (dead['status'], dead['error'], dead['failures']) == ('dead', 'dns', 3)
    assert dead['documents_count'] == 2
    assert sorted(d['document_id'] for d in dead['documents']) == sorted(
        [links.route1.document_id, links.waypoint1.document_id]
    )
    assert {'title', 'title_prefix', 'langs', 'document_type'} <= set(
        dead['documents'][0]
    )


def test_list_filters(client, links):
    assert _urls(_list(client, '?status=moved,ok').json) == [
        'http://moved.example/old',
        'http://ok.example/',
    ]
    assert _urls(_list(client, '?host=Dead.example').json) == ['http://dead.example/a']
    reviewed = _list(client, '?reviewed=true&status=offsite,blocked').json
    assert _urls(reviewed) == ['http://genuine.example/x', 'http://trusted.example/y']
    assert reviewed['links'][1]['host_review'] == 'trusted'
    assert _urls(_list(client, '?offset=1&limit=1').json) == ['http://parked.example/']


def test_reviewed_but_redirected(client, session, links):
    """A link reviewed genuine that leads to a new address stays to do."""
    genuine = session.query(LinkCheck).filter(
        LinkCheck.url == 'http://genuine.example/x'
    )
    genuine.update({LinkCheck.final_url: 'https://other.example/x'})
    trusted_moved = 'http://trusted.example/z'
    _write(session, links.waypoint1, f'[t]({trusted_moved})')
    _check(session, trusted_moved, 'moved', final_url='https://trusted.example/z')
    session.flush()

    # listed with the links to review, and still with the reviewed ones
    assert _urls(_list(client).json) == [
        'http://dead.example/a',
        'http://genuine.example/x',
        'http://parked.example/',
        'http://taken.example/',
    ]
    assert _urls(_list(client, '?status=moved').json) == [
        'http://moved.example/old',
        trusted_moved,
    ]
    reviewed = _list(client, '?reviewed=true&status=offsite,moved').json
    assert _urls(reviewed) == ['http://genuine.example/x', trusted_moved]
    assert all(link['replaceable'] for link in reviewed['links'])

    # replaced, or not redirected any more: reviewed only
    genuine.update({LinkCheck.final_url: None})
    session.flush()
    assert 'http://genuine.example/x' not in _urls(_list(client).json)


def test_search(client, links):
    every = '&status=' + ','.join(STATUS_ORDER)
    assert _urls(_list(client, '?q=MOVED.example' + every).json) == [
        'http://moved.example/old'
    ]
    assert _urls(_list(client, '?q=example/' + every + '&host=ok.example').json) == [
        'http://ok.example/'
    ]
    # the wildcards of LIKE are plain characters
    assert _urls(_list(client, '?q=%25' + every).json) == []
    assert _urls(_list(client, '?q=_' + every).json) == []


def _uncheckable_links(session, docs):  # noqa: F811
    """Two links of a site that refuses the checker (and the dead one)."""
    _write(
        session,
        docs.waypoint1,
        '[d](http://dead.example/a) [1](http://gallica.example/1) '
        '[2](http://gallica.example/2)',
    )
    session.add(LinkHost(host='gallica.example', inconclusive=HOST_BACKOFF_AFTER))
    session.flush()
    _check(session, 'http://gallica.example/1', 'unchecked', http_status=403)
    _check(session, 'http://gallica.example/2', 'unchecked', http_status=403)


def test_hand_checks(client, session, links, user_ids):
    _uncheckable_links(session, links)
    body = _list(client, '?hand=true').json
    assert _urls(body) == ['http://gallica.example/1', 'http://gallica.example/2']
    assert (body['total'], body['hand_checks']) == (2, 2)
    first = body['links'][0]
    assert (first['host_uncheckable'], first['hand_check_due']) == (True, True)
    assert first['reviewed_by'] is None
    # the others: the checker reads their site
    dead = _list(client).json['links'][0]
    assert (dead['host_uncheckable'], dead['hand_check_due']) == (False, False)

    # checked by hand: still the right page
    _post(client, 'review', {'url': 'http://gallica.example/1', 'review': 'genuine'})
    body = _list(client, '?hand=true').json
    assert _urls(body) == ['http://gallica.example/2']
    reviewed = _list(client, '?reviewed=true&status=unchecked').json['links'][0]
    assert reviewed['url'] == 'http://gallica.example/1'
    assert reviewed['reviewed_by']['user_id'] == user_ids['moderator']
    assert reviewed['reviewed_by']['name']
    assert reviewed['hand_check_due'] is False

    # a year later: to check again, still credited meanwhile
    check = session.get(LinkCheck, 'http://gallica.example/1')
    check.reviewed_at = datetime.now(UTC) - timedelta(days=366)
    session.flush()
    # the never checked by hand first
    assert _urls(_list(client, '?hand=true').json) == [
        'http://gallica.example/2',
        'http://gallica.example/1',
    ]
    assert rel.credited_urls(session, [check.url], datetime.now(UTC)) == {check.url}


def test_trusted_host_no_hand_check(client, session, links):
    _uncheckable_links(session, links)
    _post(client, 'review-host', {'host': 'gallica.example', 'review': 'trusted'})
    body = _list(client, '?hand=true').json
    assert (body['total'], body['hand_checks']) == (0, 0)
    # still a site the checker cannot read
    trusted = _list(client, '?reviewed=true&status=unchecked').json['links'][0]
    assert (trusted['host_uncheckable'], trusted['hand_check_due']) == (True, False)


def test_gone(client, session, links):
    _uncheckable_links(session, links)
    _post(client, 'review-host', {'host': 'gallica.example', 'review': 'trusted'})
    url = 'http://gallica.example/2'
    assert rel.credited_urls(session, [url], datetime.now(UTC)) == {url}

    _post(client, 'review', {'url': url, 'review': 'gone'})
    # not credited, even of a trusted host; listed (gone), no more to check
    assert rel.credited_urls(session, [url], datetime.now(UTC)) == set()
    body = _list(client).json
    assert body['counts']['gone'] == 1
    gone = next(link for link in body['links'] if link['url'] == url)
    assert (gone['status'], gone['review']) == ('unchecked', 'gone')
    assert _urls(_list(client, '?status=gone').json) == [url]
    assert url not in _urls(_list(client, '?hand=true').json)

    # back: no review
    _post(client, 'review', {'url': url})
    assert _list(client).json['counts']['gone'] == 0


def test_review_link(client, session, links, user_ids):
    url = 'http://parked.example/'
    assert _post(client, 'review', {'url': url, 'review': 'genuine'}).json == {
        'url': url,
        'review': 'genuine',
    }
    session.expire_all()
    check = session.get(LinkCheck, url)
    assert (check.review, check.reviewed_by) == ('genuine', user_ids['moderator'])
    # genuine until its title changes completely: from the title seen now
    assert check.first_title == 'parked.example'
    # for sale: never credited, still listed though reviewed
    assert _urls(_list(client).json).count(url) == 1
    # a link reviewed genuine: settled, but one that moved, still to replace
    every = '?status=' + ','.join(STATUS_ORDER)
    _post(client, 'review', {'url': 'http://ok.example/', 'review': 'genuine'})
    assert 'http://ok.example/' not in _urls(_list(client, every).json)
    _post(client, 'review', {'url': 'http://moved.example/old', 'review': 'genuine'})
    assert 'http://moved.example/old' in _urls(_list(client, every).json)

    _post(client, 'review', {'url': url})
    session.expire_all()
    check = session.get(LinkCheck, url)
    assert (check.review, check.reviewed_by, check.reviewed_at) == (None, None, None)


def test_review_suspect(client, session, links):
    url = 'http://suspect.example/'
    _write(session, links.route1, f'[s]({url})')
    _check(
        session,
        url,
        'suspect',
        first_title='Topo du Vercors',
        last_title='Le nouveau site',
        next_check_at=NOW + timedelta(days=30),
    )
    assert rel.credited_urls(session, [url], datetime.now(UTC)) == set()

    _post(client, 'review', {'url': url, 'review': 'genuine'})
    session.expire_all()
    check = session.get(LinkCheck, url)
    # credited at once, checked again at the next run against the new title
    assert rel.credited_urls(session, [url], datetime.now(UTC)) == {url}
    assert check.first_title == 'Le nouveau site'
    assert check.next_check_at == RECHECK_AT

    # a host waiting after answers telling nothing: asked at the next run too
    host = session.get(LinkHost, 'suspect.example')
    host.inconclusive = HOST_BACKOFF_AFTER
    host.next_request_at = datetime(2099, 1, 1, tzinfo=UTC)
    check.review = None
    session.flush()
    _post(client, 'review', {'url': url, 'review': 'genuine'})
    session.expire_all()
    assert session.get(LinkHost, 'suspect.example').next_request_at is None


def test_review_host_and_recheck(client, session, links):
    every = '?status=' + ','.join(STATUS_ORDER)
    _post(client, 'review-host', {'host': 'Ok.example', 'review': 'trusted'})
    assert _urls(_list(client, every).json).count('http://ok.example/') == 0
    _post(client, 'review-host', {'host': 'ok.example'})
    assert _urls(_list(client, every).json).count('http://ok.example/') == 1

    # what trusting a site does not credit stays listed: parked, suspect
    _post(client, 'review-host', {'host': 'parked.example', 'review': 'trusted'})
    assert _urls(_list(client).json).count('http://parked.example/') == 1
    _check(session, 'http://suspect.example/', 'suspect', host_review='trusted')
    _write(
        session,
        links.route1,
        links.route1.locales[0].description + ' [s](http://suspect.example/)',
    )
    assert _urls(_list(client).json).count('http://suspect.example/') == 1
    # but a suspect one reviewed genuine since: credited, settled
    _post(client, 'review', {'url': 'http://suspect.example/', 'review': 'genuine'})
    assert _urls(_list(client).json).count('http://suspect.example/') == 0

    # a trusted host, a genuine link: still listed once gone (dead, failing)
    _post(client, 'review-host', {'host': 'dead.example', 'review': 'trusted'})
    body = _list(client).json
    assert _urls(body).count('http://dead.example/a') == 1
    assert body['links'][0]['host_review'] == 'trusted'
    assert (
        _urls(_list(client, '?reviewed=true').json).count('http://dead.example/a') == 1
    )

    _post(client, 'recheck', {'url': 'http://dead.example/a'})
    session.expire_all()
    assert session.get(LinkCheck, 'http://dead.example/a').next_check_at == RECHECK_AT

    # a host waiting after answers telling nothing: asked at the next run too
    host = session.get(LinkHost, 'dead.example')
    host.inconclusive = HOST_BACKOFF_AFTER
    host.next_request_at = datetime(2099, 1, 1, tzinfo=UTC)
    session.flush()
    _post(client, 'recheck', {'url': 'http://dead.example/a'})
    session.expire_all()
    assert session.get(LinkHost, 'dead.example').next_request_at is None


def test_review_refused(client, links):
    _post(client, 'review', {'url': 'http://unknown.example/'}, status=400)
    _post(client, 'review-host', {'host': 'unknown.example'}, status=400)
    _post(client, 'recheck', {'url': 'http://unknown.example/'}, status=400)
    _post(client, 'review', {'url': 'http://ok.example/', 'review': 'nice'}, status=422)
    _post(
        client, 'review-host', {'host': 'ok.example', 'review': 'genuine'}, status=422
    )


def test_reserved_to_the_moderators(client, links):
    _list(client, username='contributor', status=403)
    client.get('/documents/external-links', status=403)
    _post(
        client,
        'review',
        {'url': 'http://ok.example/', 'review': 'genuine'},
        username='contributor',
        status=403,
    )


def test_google_short_address_not_to_replace(client, session, links):
    """A short address of Google reviewed genuine: done, not to replace."""
    short = 'https://youtu.be/abc'
    _write(session, links.waypoint1, f'[v]({short})')
    _check(
        session,
        short,
        'ok',
        review='genuine',
        final_url='https://www.youtube.com/watch?v=abc&feature=youtu.be',
    )
    assert short not in _urls(_list(client).json)
    reviewed = _list(client, '?reviewed=true&status=ok&host=youtu.be').json
    assert _urls(reviewed) == [short]
    assert not reviewed['links'][0]['replaceable']
