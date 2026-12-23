import ipaddress
import socket
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from c2corg_api.jobs import link_checker
from c2corg_api.linkcheck import checker, replace
from c2corg_api.linkcheck import classify as c
from c2corg_api.linkcheck import fetch as f
from c2corg_api.models import DBSession
from c2corg_api.models.link_check import (
    BLOCKED,
    DEAD,
    FAILING,
    GENUINE,
    OK,
    SUSPECT,
    UNCHECKED,
    LinkCheck,
    LinkHost,
)
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.markdown import update_text_references

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)

# the addresses of the hosts of the tests
ADDRESSES = {
    'example.com': '93.184.215.14',
    'www.example.com': '93.184.215.14',
    'other.example': '93.184.215.15',
    'parked.example': '93.184.215.16',
    'redis': '10.0.0.5',
    'evil.example': '127.0.0.1',
    'metadata.example': '169.254.169.254',
    'mixed.example': ('93.184.215.17', '192.168.1.2'),
}


class FakeResponse:
    def __init__(self, status, headers=None, body=b''):
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.read = 0

    def read1(self, size):
        chunk = self.body[self.read : self.read + size]
        self.read += len(chunk)
        return chunk

    def release_conn(self):
        # the same page can be requested again
        self.read = 0

    def close(self):
        pass


@pytest.fixture
def network(monkeypatch):
    """A fake DNS and web: {url: FakeResponse}; the safety checks are real."""
    pages = {}

    def getaddrinfo(host, port, type=0, **kwargs):
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            family = socket.AF_INET if address.version == 4 else socket.AF_INET6
            return [(family, socket.SOCK_STREAM, 6, '', (host, port))]
        if host not in ADDRESSES:
            raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')
        addresses = ADDRESSES[host]
        if isinstance(addresses, str):
            addresses = (addresses,)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, port)) for a in addresses
        ]

    def _open(scheme, host, port, path, deadline, watchdog, image=False):
        f.resolve_public(host, port)
        url = f'{scheme}://{host}{path}'
        if url not in pages:
            return FakeResponse(404, {'Content-Type': 'text/html'})
        return pages[url]

    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)
    monkeypatch.setattr(f, '_open', _open)
    return pages


def _page(title, body='', status=200):
    html = f'<html><head><title>{title}</title></head><body>{body}</body></html>'
    return FakeResponse(
        status, {'Content-Type': 'text/html; charset=utf-8'}, html.encode()
    )


def _redirect(location, status=301):
    return FakeResponse(status, {'Location': location})


@pytest.mark.parametrize(
    ('url', 'error'),
    [
        ('http://redis/', f.PRIVATE),
        ('http://evil.example/', f.PRIVATE),
        ('http://metadata.example/latest/', f.PRIVATE),
        # one private address is enough
        ('http://mixed.example/', f.PRIVATE),
        ('http://127.0.0.1/', f.PRIVATE),
        ('http://[::1]/', f.PRIVATE),
        ('http://example.com:6379/', f.PORT),
        ('http://nowhere.example/', f.DNS),
    ],
)
def test_fetch_refuses(network, url, error):
    assert f.fetch(url).error == error


def test_fetch_checks_each_redirection(network):
    network['http://example.com/a'] = _redirect('https://example.com/b')
    network['https://example.com/b'] = _redirect('http://redis/')
    answer = f.fetch('http://example.com/a')
    assert answer.error == f.PRIVATE
    assert answer.urls == [
        'http://example.com/a',
        'https://example.com/b',
        'http://redis/',
    ]

    network['https://example.com/b'] = _redirect('gopher://example.com/')
    assert f.fetch('http://example.com/a').error == f.SCHEME


def test_fetch_follows_redirections(network):
    network['http://example.com/a'] = _redirect('/b')
    network['http://example.com/b'] = _page('Topo &amp; refuge  ')
    answer = f.fetch('http://example.com/a')
    assert (answer.http_status, answer.final_url, answer.title) == (
        200,
        'http://example.com/b',
        'Topo & refuge',
    )

    # the #fragment kept (a page of a PDF), unless the redirection gives one
    network['http://example.com/c'] = _redirect('https://example.com/c.pdf')
    network['https://example.com/c.pdf'] = _page('PDF')
    answer = f.fetch('http://example.com/c#page=187')
    assert answer.final_url == 'https://example.com/c.pdf#page=187'
    network['http://example.com/d'] = _redirect('/b#topo')
    assert f.fetch('http://example.com/d#page=2').final_url == (
        'http://example.com/b#topo'
    )
    # an empty fragment of the Location is a fragment too
    network['http://example.com/e'] = _redirect('/b#')
    assert f.fetch('http://example.com/e#page=2').final_url == 'http://example.com/b#'

    network['http://example.com/loop'] = _redirect('/loop')
    assert f.fetch('http://example.com/loop').error == f.TOO_MANY_REDIRECTS


def _answer(url, status=200, title=None, text='', final_url=None, error=None):
    answer = f.Answer(url=url, http_status=status, title=title, text=text, error=error)
    answer.urls = [url] if final_url is None else [url, final_url]
    return answer


@pytest.mark.parametrize(
    ('answer', 'reference', 'outcome'),
    [
        (_answer('http://a.example/x', title='Topo'), None, c.OK),
        # http to https, www., a final slash: the same page
        (
            _answer('http://a.example/x', final_url='https://www.a.example/x/'),
            None,
            c.OK,
        ),
        (_answer('http://a.example/x', final_url='http://a.example/y'), None, c.MOVED),
        (_answer('http://a.fr/x', final_url='https://www.a.com/x'), None, c.MOVED),
        (_answer('http://a.example/x', final_url='http://b.example/'), None, c.OFFSITE),
        # two blogs of a blog platform are two sites
        (
            _answer('http://a.blogspot.com/', final_url='http://b.blogspot.com/'),
            None,
            c.OFFSITE,
        ),
        (
            _answer('http://x.blogspot.fr/a', final_url='http://x.blogspot.com/a'),
            None,
            c.MOVED,
        ),
        # sent to the home page or a login page: the page is gone
        (
            _answer('http://a.fr/valanghe/', final_url='https://meteo.a.fr/it/home'),
            None,
            c.HOME,
        ),
        (_answer('http://a.fr/fiche-123', final_url='https://www.a.fr/'), None, c.HOME),
        (_answer('http://a.fr/?id=3', final_url='https://a.fr/fr/'), None, c.HOME),
        (_answer('http://a.fr/', final_url='https://a.fr/fr/'), None, c.MOVED),
        (_answer('http://a.fr', final_url='https://a.fr/accueil'), None, c.MOVED),
        (
            _answer(
                'http://a.fr/picture.php?/912',
                final_url='https://a.fr/identification.php?r=1',
            ),
            None,
            c.LOGIN,
        ),
        (
            _answer('http://a.fr/login', final_url='https://a.fr/account/login'),
            None,
            c.MOVED,
        ),
        # a #fragment a redirection kept is no login page, an app route is
        (
            _answer('http://a.fr/old', final_url='https://a.fr/new#login'),
            None,
            c.MOVED,
        ),
        (_answer('http://a.fr/old', final_url='https://a.fr/#/login'), None, c.LOGIN),
        (
            _answer(
                'http://a.fr/articles/page.php?id=756',
                final_url='https://a.fr/articles/patagonia-756',
            ),
            None,
            c.MOVED,
        ),
        # a site deleted from its hosting platform, a login page on another site
        (
            _answer(
                'http://abert.fr/topo',
                final_url='https://wordpress.com/typo/?subdomain=abert',
            ),
            None,
            c.CLOSED,
        ),
        (
            _answer(
                'http://27crags.com/x',
                final_url='https://thetopo.com/beta/login?return_to=x',
            ),
            None,
            c.LOGIN,
        ),
        # a site moved to another domain, the path kept: the same page
        (
            _answer('http://27crags.com/x', final_url='https://thetopo.com/x'),
            None,
            c.MOVED,
        ),
        (
            _answer(
                'http://fcorpet.free.fr/Denis/M//Tchuk/a.html?m=1',
                final_url='https://www.corpet.net/Denis/M/Tchuk/a.html?m=1',
            ),
            None,
            c.MOVED,
        ),
        # on another site too: a spam title, a page changed completely
        (
            _answer(
                'http://a.example/x',
                final_url='http://casino.example/',
                title='Best online casino 2026',
            ),
            None,
            c.SUSPECT,
        ),
        (
            _answer('http://a.example/x', final_url='http://b.example/', title='Achat'),
            'Topo du Vercors',
            c.SUSPECT,
        ),
        (
            _answer(
                'http://a.example/x', final_url='http://b.example/', title='Vercors'
            ),
            'Topo du Vercors',
            c.OFFSITE,
        ),
        # the path changed, the query, or a home page: maybe another site
        (
            _answer('http://27crags.com/x', final_url='https://thetopo.com/crags/x'),
            None,
            c.OFFSITE,
        ),
        (
            _answer('http://a.example/x?id=1', final_url='http://b.example/x?id=2'),
            None,
            c.OFFSITE,
        ),
        (
            _answer(
                'http://a.example/index.html', final_url='http://b.example/index.html'
            ),
            None,
            c.OFFSITE,
        ),
        # Blogger, the domain of a country to .com
        (
            _answer(
                'http://x.blogspot.co.ke/2013/a.html',
                final_url='http://x.blogspot.com/2013/a.html',
            ),
            None,
            c.MOVED,
        ),
        (
            _answer('http://x.blogspot.co.ke/', final_url='http://y.blogspot.com/'),
            None,
            c.OFFSITE,
        ),
        (_answer('https://bit.ly/x', final_url='https://topo.example/'), None, c.OK),
        # a topic of the forum renamed, or linked by its id: the same topic
        (
            _answer(
                'https://forum.camptocamp.org/t/old-title/302010',
                final_url='https://forum.camptocamp.org/t/new-title/302010',
            ),
            None,
            c.OK,
        ),
        (
            _answer(
                'http://forum.camptocamp.org/t/302010/4',
                final_url='https://forum.camptocamp.org/t/new-title/302010/4',
            ),
            None,
            c.OK,
        ),
        # another post, another topic, a category renamed: moved
        (
            _answer(
                'https://forum.camptocamp.org/t/title/302010/4',
                final_url='https://forum.camptocamp.org/t/title/302010/5',
            ),
            None,
            c.MOVED,
        ),
        (
            _answer(
                'https://forum.camptocamp.org/t/title/302010',
                final_url='https://forum.camptocamp.org/t/title/302011',
            ),
            None,
            c.MOVED,
        ),
        (
            _answer(
                'https://forum.camptocamp.org/c/site/v6-suggestions',
                final_url='https://forum.camptocamp.org/c/site/c2c-suggestions/136',
            ),
            None,
            c.MOVED,
        ),
        # the rule is for the forum of the site only
        (
            _answer(
                'https://forum.example/t/old-title/302010',
                final_url='https://forum.example/t/new-title/302010',
            ),
            None,
            c.MOVED,
        ),
        # a shortener to a dead, spam or changed page: as any other link
        (
            _answer('https://goo.gl/x', final_url='https://topo.example/', status=404),
            None,
            c.FAILURE,
        ),
        (
            _answer(
                'https://goo.gl/x',
                final_url='https://casino.example/',
                title='Best online casino 2026',
            ),
            None,
            c.SUSPECT,
        ),
        (
            _answer('https://bit.ly/x', final_url='https://b.example/', title='Achat'),
            'Topo du Vercors',
            c.SUSPECT,
        ),
        (
            _answer(
                'https://maps.app.goo.gl/x',
                final_url='https://www.google.fr/maps/@44.3,6.1',
                title='Google Maps',
            ),
            'Google Maps',
            c.OK,
        ),
        (_answer('http://a.example/', text='This domain is for sale!'), None, c.PARKED),
        (
            _answer('http://a.example/', text='<a href="https://dan.com/x">'),
            None,
            c.PARKED,
        ),
        (_answer('http://a.example/', text='jordan.com'), None, c.OK),
        (
            _answer('http://a.example/', title='Best online casino 2026'),
            None,
            c.SUSPECT,
        ),
        (_answer('http://a.example/', title='Sexten Dolomiten'), None, c.OK),
        # a spam word already in the title of reference: no takeover
        (
            _answer('http://a.example/', title='Coups de poker dans la face nord'),
            'Coups de poker dans la face nord',
            c.OK,
        ),
        (
            _answer('http://a.example/', title='Coups de poker, Bionnassay'),
            'Bionnassay, la face nord',
            c.SUSPECT,
        ),
        (
            _answer('http://a.example/', title='Achat rapide'),
            'Topo du Vercors',
            c.SUSPECT,
        ),
        (
            _answer('http://a.example/', title='Le Vercors, topo'),
            'Topo du Vercors',
            c.OK,
        ),
        (_answer('http://a.example/', title=None), 'Topo du Vercors', c.OK),
        (_answer('http://a.example/', title='Page introuvable'), None, c.FAILURE),
        # a video of YouTube that is not there: 200, titled " - YouTube"
        (
            _answer('https://www.youtube.com/watch?v=aaaaaaaaaaa', title=' - YouTube'),
            'Arête des Cosmiques - YouTube',
            c.FAILURE,
        ),
        (
            _answer(
                'https://youtu.be/aaaaaaaaaaa',
                title=' - YouTube',
                final_url='https://www.youtube.com/watch?v=aaaaaaaaaaa&feature=youtu.be',
            ),
            None,
            c.FAILURE,
        ),
        (
            _answer(
                'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                title='Arête des Cosmiques - YouTube',
            ),
            'Arête des Cosmiques - YouTube',
            c.OK,
        ),
        # the home page or a channel of YouTube, titled so: no video to miss
        (_answer('https://www.youtube.com/', title='YouTube'), None, c.OK),
        (_answer('https://www.youtube.com/@c2corg', title=' - YouTube'), None, c.OK),
        # " - YouTube" elsewhere is a title as another
        (_answer('http://a.example/watch', title=' - YouTube'), None, c.OK),
        (_answer('http://a.example/', status=404), None, c.FAILURE),
        (_answer('http://a.example/', status=410), None, c.FAILURE),
        (_answer('http://a.example/', status=None, error=f.DNS), None, c.FAILURE),
        # a password asked for: not there for readers
        (_answer('http://a.example/', status=401), None, c.LOGIN),
        (_answer('http://a.example/', status=None, error=f.TLS), None, c.FAILURE),
        (_answer('http://a.example/', status=None, error=f.REFUSED), None, c.FAILURE),
        # the site answers, or may answer later: not a failure
        (_answer('http://a.example/', status=403), None, c.INCONCLUSIVE),
        (_answer('http://a.example/', status=429), None, c.INCONCLUSIVE),
        (_answer('http://a.example/', status=503), None, c.INCONCLUSIVE),
        (
            _answer('http://a.example/', status=None, error=f.TIMEOUT),
            None,
            c.INCONCLUSIVE,
        ),
        (
            _answer('http://a.example/', status=None, error=f.TLS_CHAIN),
            None,
            c.INCONCLUSIVE,
        ),
        (
            _answer('http://a.example/', status=None, error=f.DNS_TEMPORARY),
            None,
            c.INCONCLUSIVE,
        ),
        (_answer('http://a.example:8080/', status=None, error=f.PORT), None, c.BLOCKED),
    ],
)
def test_classify(answer, reference, outcome):
    assert c.classify(answer.url, answer, reference) == outcome


def _check(**kwargs):
    return LinkCheck(
        url='http://a.example/',
        host='a.example',
        status=UNCHECKED,
        failures=0,
        last_seen_at=NOW,
        **kwargs,
    )


def test_dead_after_failures_weeks_apart():
    check = _check()
    failure = _answer(check.url, status=404)
    for days in (0, 7):
        checker.apply(check, c.FAILURE, failure, NOW + timedelta(days=days))
        assert check.status == FAILING
    # a third failure, but not 14 days after the first one
    checker.apply(check, c.FAILURE, failure, NOW + timedelta(days=13))
    assert (check.status, check.failures) == (FAILING, 3)
    checker.apply(check, c.FAILURE, failure, NOW + timedelta(days=14))
    assert check.status == DEAD
    assert check.next_check_at >= NOW + timedelta(days=14 + 72)

    # a site down for a while: nothing changes
    checker.apply(check, c.INCONCLUSIVE, _answer(check.url, status=503), NOW)
    assert (check.status, check.failures) == (DEAD, 4)

    # back
    checker.apply(check, c.OK, _answer(check.url, title='Topo'), NOW)
    assert (check.status, check.failures, check.first_failure_at) == (OK, 0, None)
    assert (check.first_title, check.last_ok_at) == ('Topo', NOW)
    assert NOW + timedelta(days=24) <= check.next_check_at <= NOW + timedelta(days=36)


def test_permanent_redirections_recorded():
    check = _check()
    answer = _answer(check.url, final_url='https://a.example/y')
    answer.statuses = [301, 200]
    checker.apply(check, c.MOVED, answer, NOW)
    assert check.permanent is True
    answer.statuses = [302, 200]
    checker.apply(check, c.MOVED, answer, NOW)
    assert check.permanent is False
    checker.apply(check, c.OK, _answer(check.url), NOW)
    assert (check.final_url, check.permanent) == (None, None)


def test_genuine_until_the_page_changes():
    check = _check(first_title='Topo', review=GENUINE, reviewed_by=1, reviewed_at=NOW)
    checker.apply(check, c.OFFSITE, _answer(check.url, title='Topo'), NOW)
    assert check.review == GENUINE
    checker.apply(check, c.SUSPECT, _answer(check.url, title='Casino'), NOW)
    assert (check.status, check.review, check.reviewed_by) == (SUSPECT, None, None)
    assert check.error == c.TITLE_CHANGED


def test_suspect_reason():
    assert c.suspect_reason('Achat rapide', 'Topo du Vercors') == c.TITLE_CHANGED
    assert c.suspect_reason('Topo du Vercors, casino', 'Topo du Vercors') == (
        c.SPAM_TITLE
    )
    assert c.suspect_reason('Best online casino', None) == c.SPAM_TITLE
    assert c.suspect_reason('Coups de poker', 'Coups de poker') is None
    assert c.suspect_reason('Topo du Vercors', 'Topo du Vercors') is None


def test_genuine_spam_word_kept():
    # a spam word in the title seen at the review: genuine, checked again ok
    title = 'Coups de poker dans la face nord de Bionnassay'
    check = _check(first_title=title, review=GENUINE, reviewed_by=1, reviewed_at=NOW)
    answer = _answer(check.url, title=title)
    outcome = c.classify(check.url, answer, check.first_title)
    checker.apply(check, outcome, answer, NOW)
    assert (check.status, check.review, check.error) == (OK, GENUINE, None)


def _robots(network, text, host='example.com'):
    network[f'http://{host}/robots.txt'] = FakeResponse(
        200, {'Content-Type': 'text/plain'}, text.encode()
    )


def test_robots(network):
    host = LinkHost(host='example.com')
    _robots(network, 'User-agent: *\nDisallow: /private/\n')
    assert checker.robots_allow(host, 'http://example.com/topo', NOW) == (True, True)
    # read again after a week only
    assert checker.robots_allow(host, 'http://example.com/private/x', NOW) == (
        False,
        False,
    )
    # no robots.txt: everything allowed
    del network['http://example.com/robots.txt']
    later = NOW + timedelta(days=8)
    assert checker.robots_allow(host, 'http://example.com/private/x', later) == (
        True,
        True,
    )
    # unreachable: try later
    network['http://example.com/robots.txt'] = FakeResponse(503)
    host.robots_fetched_at = None
    assert checker.robots_allow(host, 'http://example.com/', NOW)[0] is None


def _write(session, document, text):
    locale = document.locales[0]
    locale.description = text
    session.flush()
    update_text_references([locale])
    session.flush()


def _statuses(session):
    session.expire_all()
    return {
        check.url: check.status
        for check in session.query(LinkCheck).order_by(LinkCheck.url)
    }


def test_run(network, session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker.time, 'sleep', lambda s: None)
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    _write(
        session,
        docs.route1,
        '[a](http://example.com/a) [b](http://example.com/b) '
        '[c](http://example.com/private/c) [o](http://other.example/o) '
        '[p](http://parked.example/) [r](http://redis/)',
    )
    # an outing: not collaborative
    _write(session, docs.outing1, '[x](http://example.com/outing)')
    _robots(network, 'User-agent: *\nDisallow: /private/\n')
    network['http://example.com/a'] = _page('Topo A')
    network['http://example.com/b'] = _page('Topo B')
    network['http://other.example/o'] = _redirect('http://parked.example/')
    network['http://parked.example/'] = _page('Domain', 'Buy this domain')
    # one URL per host per run (robots.txt first): 4 hosts
    assert checker.run_in(DBSession, 10, NOW) == 8
    statuses = _statuses(session)
    assert 'http://example.com/outing' not in statuses
    # blocked by the robots.txt just read: no request, not one per host
    assert statuses['http://example.com/private/c'] == BLOCKED
    assert list(statuses.values()).count(UNCHECKED) == 1
    assert statuses['http://redis/'] == FAILING

    # a host waits a minute
    assert checker.run_in(DBSession, 10, NOW) == 0
    later = NOW + timedelta(minutes=2)
    assert checker.run_in(DBSession, 10, later) == 1
    assert _statuses(session) == {
        'http://example.com/a': OK,
        'http://example.com/b': OK,
        'http://example.com/private/c': BLOCKED,
        'http://other.example/o': c.PARKED,
        'http://parked.example/': c.PARKED,
        'http://redis/': FAILING,
    }

    # a URL no text links any more is forgotten after 90 days
    _write(session, docs.route1, '[a](http://example.com/a)')
    checker.sync_link_checks(session, NOW + timedelta(days=91))
    assert list(_statuses(session)) == ['http://example.com/a']


def _due(session, host, paths, robots_txt, fetched_at=NOW):
    session.add(
        LinkHost(
            host=host,
            robots_txt=robots_txt,
            robots_fetched_at=fetched_at,
            next_request_at=NOW + timedelta(days=3),
        )
    )
    for path in paths:
        session.add(
            LinkCheck(
                url=f'http://{host}/{path}',
                host=host,
                status=UNCHECKED,
                failures=0,
                last_seen_at=NOW,
            )
        )
    session.flush()


def test_block_by_robots(network, session):
    # no request at all, even to a host waiting (next_request_at)
    _due(
        session,
        'example.com',
        ('a', 'private/b', 'private/c'),
        'User-agent: *\nDisallow: /private/',
    )
    # robots.txt more than a week old: the check reads it again first
    _due(
        session,
        'other.example',
        ('private/d',),
        'User-agent: *\nDisallow: /private/',
        NOW - timedelta(days=8),
    )
    assert checker.block_by_robots(session, NOW) == 2
    assert checker.block_by_robots(session, NOW, limit=1) == 0
    statuses = _statuses(session)
    assert statuses == {
        'http://example.com/a': UNCHECKED,
        'http://example.com/private/b': BLOCKED,
        'http://example.com/private/c': BLOCKED,
        'http://other.example/private/d': UNCHECKED,
    }
    check = session.get(LinkCheck, 'http://example.com/private/b')
    assert check.last_checked_at == NOW
    assert check.next_check_at > NOW + timedelta(days=20)


def test_block_by_robots_limit(network, session):
    _due(
        session,
        'example.com',
        ('private/a', 'private/b', 'private/c'),
        'User-agent: *\nDisallow: /',
    )
    assert checker.block_by_robots(session, NOW, limit=2) == 2
    assert list(_statuses(session).values()).count(BLOCKED) == 2


def test_one_run_at_a_time(db_engine, monkeypatch):
    def fail(*args):
        raise AssertionError('a second run must not start')

    monkeypatch.setattr(checker, '_run', fail)
    with db_engine.connect() as other:
        other.execute(text('select pg_advisory_lock(:key)'), {'key': checker._LOCK_KEY})
        try:
            assert checker.run(db_engine) == 0
        finally:
            other.execute(
                text('select pg_advisory_unlock(:key)'), {'key': checker._LOCK_KEY}
            )
            other.commit()


def test_nul_characters_dropped(network):
    network['http://example.com/'] = FakeResponse(
        200, {'Content-Type': 'text/html'}, b'<title>To\x00po</title>\x00'
    )
    answer = f.fetch('http://example.com/')
    assert (answer.title, '\x00' in answer.text) == ('Topo', False)


def test_an_error_does_not_stop_the_run(network, session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker.time, 'sleep', lambda s: None)
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    _write(
        session, docs.route1, '[a](http://example.com/a) [o](http://other.example/o)'
    )
    network['http://other.example/o'] = _page('Topo O')
    real_fetch = checker.fetch

    def fetch(url, read_body=True):
        if url == 'http://example.com/a':
            raise RuntimeError('odd page')
        return real_fetch(url, read_body)

    monkeypatch.setattr(checker, 'fetch', fetch)
    _robots(network, '')
    checker.run_in(DBSession, 10, NOW)

    session.expire_all()
    odd = session.get(LinkCheck, 'http://example.com/a')
    assert odd.status == UNCHECKED
    assert odd.next_check_at.astimezone(UTC) == NOW + checker.FAILING_INTERVAL
    assert session.get(LinkCheck, 'http://other.example/o').status == OK


@pytest.mark.parametrize(
    ('url', 'local'),
    [
        ('http://file:///C:/Users/B%C3%A9/Downloads/Horaire.pdf', True),
        ('https://file/topo.pdf', True),
        ('http://C:/Users/topo.pdf', True),
        ('http://example.com/file:///C:/topo.pdf', False),
        ('http://files.example.com/topo.pdf', False),
        ('http://x.example/', False),
    ],
)
def test_is_local_file(url, local):
    assert c.is_local_file(url) is local


@pytest.mark.parametrize(
    ('url', 'outcome'),
    [
        ('http://file:///C:/topo.pdf', c.LOCAL_FILE),
        ('http://http://www.example.com/a', c.MALFORMED),
        ('http://http//www.example.com/a', c.MALFORMED),
        ('http://https://example.com/', c.MALFORMED),
        ('http://http.example.com/a', None),
        ('http://example.com/http://a', None),
    ],
)
def test_unusable(url, outcome):
    assert c.unusable(url) == outcome


def test_local_file_dead_at_once(network, session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    url = 'http://file:///C:/Users/me/Downloads/Horaire.pdf'
    _write(session, docs.route1, f'[horaire]({url})')
    # no request, not even robots.txt
    assert checker.run_in(DBSession, 10, NOW) == 0
    session.expire_all()
    check = session.get(LinkCheck, url)
    assert (check.status, check.error, check.http_status) == (DEAD, c.LOCAL_FILE, None)
    assert check.next_check_at.astimezone(UTC) >= NOW + timedelta(days=72)


def test_malformed_dead_at_once(network, session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    url = 'http://http://www.example.com/topo'
    _write(session, docs.route1, f'[topo]({url})')
    assert checker.run_in(DBSession, 10, NOW) == 0
    session.expire_all()
    check = session.get(LinkCheck, url)
    assert (check.status, check.error) == (DEAD, c.MALFORMED)


def test_host_backoff():
    host = LinkHost(host='gallica.example', inconclusive=0)

    def wait(outcome):
        return checker.host_backoff(host, outcome, NOW) - NOW

    # a few answers telling nothing: the next minute
    for _ in range(checker.HOST_BACKOFF_AFTER - 1):
        assert wait(c.INCONCLUSIVE) == checker.HOST_INTERVAL
    # then a day, two, four... a month at most (±20 %)
    for days in (1, 2, 4, 8, 16, 30, 30, 30):
        assert (
            timedelta(days=days * 0.8)
            <= wait(c.INCONCLUSIVE)
            <= timedelta(days=days * 1.2)
        )
    assert host.inconclusive == checker.HOST_BACKOFF_AFTER + 7
    # an answer (even a failure): back to the next minute
    assert wait(c.FAILURE) == checker.HOST_INTERVAL
    assert host.inconclusive == 0


def test_host_refusing_robots_waits(network, session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker.time, 'sleep', lambda s: None)
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    count = checker.HOST_BACKOFF_AFTER + 2
    links = ' '.join(f'[{i}](http://example.com/{i})' for i in range(count))
    _write(session, docs.route1, links)
    _robots(network, '')
    for i in range(count):
        network[f'http://example.com/{i}'] = FakeResponse(403)
    now = NOW
    for _ in range(checker.HOST_BACKOFF_AFTER):
        assert checker.run_in(DBSession, 10, now) >= 1
        now += timedelta(minutes=2)
    # 5 answers telling nothing: the host waits a day, its other URLs with it
    assert checker.run_in(DBSession, 10, now) == 0
    assert checker.run_in(DBSession, 10, NOW + timedelta(hours=18)) == 0
    assert checker.run_in(DBSession, 10, NOW + timedelta(hours=30)) == 1
    session.expire_all()
    host = session.get(LinkHost, 'example.com')
    assert host.inconclusive == checker.HOST_BACKOFF_AFTER + 1
    statuses = _statuses(session)
    assert set(statuses.values()) == {UNCHECKED}


def test_trusted_host_refusing_not_due(network, session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker.time, 'sleep', lambda s: None)
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    count = checker.HOST_BACKOFF_AFTER + 3
    links = ' '.join(f'[{i}](http://example.com/{i})' for i in range(count))
    _write(session, docs.route1, links)
    checker.sync_link_checks(session, NOW)
    session.get(LinkHost, 'example.com').review = 'trusted'
    session.flush()
    _robots(network, '')
    for i in range(count):
        network[f'http://example.com/{i}'] = FakeResponse(403)
    now = NOW
    for _ in range(checker.HOST_BACKOFF_AFTER):
        checker.run_in(DBSession, 10, now)
        now += timedelta(minutes=2)
    # the host waits: its URLs are not due until its next try
    session.expire_all()
    host = session.get(LinkHost, 'example.com')
    assert host.next_request_at > now + timedelta(hours=12)
    checks = session.query(LinkCheck).filter(LinkCheck.host == 'example.com').all()
    assert all(check.next_check_at >= host.next_request_at for check in checks)
    # the next try checks one of them
    assert checker.run_in(DBSession, 10, host.next_request_at) == 1


def test_redirected_home_counts_as_a_failure():
    check = _check()
    answer = _answer(check.url + 'topo', final_url='https://a.example/')
    checker.apply(check, c.HOME, answer, NOW)
    assert (check.status, check.error, check.failures) == (FAILING, c.HOME, 1)


def test_recheck_before_the_never_checked(session):
    for url, next_check_at in (
        ('http://a.example/', None),
        ('http://b.example/', NOW - timedelta(days=1)),
        ('http://c.example/', checker.RECHECK_AT),
    ):
        host = url.split('/')[2]
        session.add(LinkHost(host=host))
        session.add(
            LinkCheck(
                url=url,
                host=host,
                status=UNCHECKED,
                failures=0,
                last_seen_at=NOW,
                next_check_at=next_check_at,
            )
        )
    session.flush()
    assert [c.url for c in checker.due_checks(session, NOW, 10)] == [
        'http://c.example/',
        'http://a.example/',
        'http://b.example/',
    ]


def test_due_checks_go_round_the_hosts(session):
    # 2 hosts already requested (a 1 earlier), b never: b, then a, then c
    for host, requested in (
        ('a.example', NOW - timedelta(hours=2)),
        ('b.example', None),
        ('c.example', NOW - timedelta(hours=1)),
    ):
        session.add(LinkHost(host=host, next_request_at=requested))
        for path in ('1', '2'):
            session.add(
                LinkCheck(
                    url=f'http://{host}/{path}',
                    host=host,
                    status=UNCHECKED,
                    failures=0,
                    last_seen_at=NOW,
                )
            )
    session.flush()
    assert [c.url for c in checker.due_checks(session, NOW, 10)] == [
        'http://b.example/1',
        'http://a.example/1',
        'http://c.example/1',
    ]


@pytest.mark.parametrize(
    ('settings', 'budget'),
    [
        ({}, checker.REQUESTS_PER_RUN),
        ({'link_checker.requests_per_run': ''}, checker.REQUESTS_PER_RUN),
        ({'link_checker.requests_per_run': '40'}, 40),
    ],
)
def test_requests_per_run_setting(monkeypatch, settings, budget):
    calls = []
    monkeypatch.setattr(
        link_checker, 'run', lambda bind, n, archive_lookups: calls.append(n)
    )
    link_checker.check_links(settings)
    assert calls == [budget]


def test_https_upgrade(network):
    # the same page over https: its address to write, as if permanently moved
    network['http://example.com/a'] = _page('Topo')
    network['https://example.com/a'] = _page('Topo')
    answer = f.fetch('http://example.com/a')
    assert checker.https_upgrade(answer, pause=False)
    assert answer.final_url == 'https://example.com/a'
    assert answer.permanently_moved

    # after a temporary redirection: temporary still
    network['http://example.com/b'] = _redirect('http://example.com/a', status=302)
    answer = f.fetch('http://example.com/b')
    assert checker.https_upgrade(answer, pause=False)
    assert answer.final_url == 'https://example.com/a'
    assert not answer.permanently_moved


@pytest.mark.parametrize(
    'secure',
    [
        None,  # no https: the fake network answers 404
        _page('Another site'),
        _redirect('https://other.example/'),
        FakeResponse(200, {'Content-Type': 'application/pdf'}, b'%PDF'),
    ],
)
def test_no_https_upgrade(network, secure):
    network['http://example.com/a'] = _page('Topo')
    if secure is not None:
        network['https://example.com/a'] = secure
    answer = f.fetch('http://example.com/a')
    assert not checker.https_upgrade(answer, pause=False)
    assert answer.final_url == 'http://example.com/a'


def test_https_upgrade_when_checked(network, session, monkeypatch):
    monkeypatch.setattr(checker.time, 'sleep', lambda s: None)
    _robots(network, '')
    network['http://example.com/a'] = _page('Topo')
    network['https://example.com/a'] = _page('Topo')
    session.add(LinkHost(host='example.com'))
    check = _check()
    check.url, check.host = 'http://example.com/a', 'example.com'
    session.add(check)
    session.flush()
    host = session.get(LinkHost, 'example.com')
    # robots.txt, the page, its https address
    assert checker.check_link(session, check, host, NOW) == 3
    assert (check.status, check.final_url, check.permanent) == (
        OK,
        'https://example.com/a',
        True,
    )
    assert replace.can_replace(check)


def test_site_without_disk_cache(tmp_path, monkeypatch):
    # the Public Suffix List is read from the package only: nothing written
    # nor locked in a cache directory another user may own
    from c2corg_api.linkcheck import classify

    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    assert not classify._extract._cache.enabled
    assert classify.site('a.blogspot.com') != classify.site('b.blogspot.com')
    assert list(tmp_path.iterdir()) == []
