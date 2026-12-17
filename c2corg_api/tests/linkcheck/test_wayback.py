from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from c2corg_api.linkcheck import checker, rel, wayback
from c2corg_api.linkcheck import fetch as f
from c2corg_api.linkcheck.replace import archive_in_text, unarchive_in_text
from c2corg_api.models.document import UpdateType
from c2corg_api.models.document_history import HistoryMetaData
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.tests.views.test_external_links_tab import _check, _write
from c2corg_api.views.document import update_version
from c2corg_api.views.external_links import _uncheckable

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
URL = 'http://www.isere-annuaire.com/curiosite/pierre-percee.htm'


def _page(title, text='', status=200, content_type='text/html'):
    return f.Answer(
        url='',
        http_status=status,
        content_type=content_type,
        title=title,
        text=text or f'<title>{title}</title><p>{title}</p>',
    )


def _cdx(*lines, status=200):
    return f.Answer(
        url='', http_status=status, content_type='text/plain', text='\n'.join(lines)
    )


class FakeArchive(wayback.Archive):
    """The archive, as answered by `answer(url, query)`; the requests made."""

    def __init__(self, answer):
        super().__init__(pause=0)
        self.answer = answer
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        self.requests += 1
        parts = urlsplit(url)
        answer = self.answer(url, {k: v[0] for k, v in parse_qs(parts.query).items()})
        if answer.http_status == 429 or answer.http_status >= 500:
            raise wayback.Refused(str(answer.http_status))
        return answer

    def copy(self, url):
        self.asked.append(url)
        self.requests += 1
        return wayback.copy_answer(self.answer(url, {}))


def _archive(captures, pages=None):
    """Captures: [(timestamp, mimetype)] of the page; pages: {path part: Answer}."""

    def answer(url, query):
        if '/cdx/' in url:
            found = sorted(captures)
            if 'from' in query:
                found = [c for c in found if c[0] >= query['from']]
            if 'to' in query:
                found = [c for c in found if c[0] <= query['to']]
            if query.get('limit') == '1':
                found = found[:1]
            if query.get('limit') == '-1':
                found = found[-1:]
            return _cdx(*(f'{t} {m}' for t, m in found))
        for part, page in (pages or {}).items():
            if part in url:
                return page
        return _page('Home', status=404)

    return FakeArchive(answer)


def _link(**kwargs):
    kwargs.setdefault('status', 'dead')
    return LinkCheck(url=kwargs.pop('url', URL), host='h', **kwargs)


def test_before_last_seen_fine():
    archive = _archive(
        [('20080506000000', 'text/html'), ('20181001000000', 'text/html')]
    )
    check = _link(last_ok_at=datetime(2015, 1, 1, tzinfo=UTC))
    assert wayback.choose(archive, URL, check, None) == ('20080506000000', 'text/html')


def test_after_added_without_last_ok_and_for_a_takeover():
    captures = [
        ('20080506000000', 'text/html'),
        ('20111117000000', 'text/html'),
        ('20181001000000', 'text/html'),
    ]
    added = datetime(2009, 7, 17, tzinfo=UTC)
    archive = _archive(captures)
    assert wayback.choose(archive, URL, _link(), added)[0] == '20111117000000'
    # a domain bought since: its last copies show the new owner
    parked = _link(status='parked', last_ok_at=datetime(2020, 1, 1, tzinfo=UTC))
    assert wayback.choose(archive, URL, parked, added)[0] == '20111117000000'
    # nothing after: the last one before
    assert (
        wayback.choose(archive, URL, _link(), datetime(2019, 1, 1, tzinfo=UTC))[0]
        == '20181001000000'
    )
    # no date: the last one; no copy at all: None
    assert wayback.choose(archive, URL, _link(), None)[0] == '20181001000000'
    assert wayback.choose(_archive([]), URL, _link(), None) is None


def test_look_up_and_doubts(session):
    check = _link(first_title='La Pierre Percée', last_seen_at=NOW)
    session.add(check)
    session.flush()
    archive = _archive(
        [('20111117113400', 'text/html')],
        {
            '20111117113400id_/http://www.isere-annuaire.com/curiosite': _page(
                'La Pierre Percée 7eme merveille du Dauphiné'
            ),
            '20111117113400id_/http://www.isere-annuaire.com/': _page('Annuaire Isère'),
        },
    )
    wayback.look_up(session, archive, check, NOW)
    assert check.archive_url == ('https://web.archive.org/web/20111117113400/' + URL)
    assert check.archive_captured_at == datetime(2011, 11, 17, 11, 34, tzinfo=UTC)
    assert check.archive_title == 'La Pierre Percée 7eme merveille du Dauphiné'
    assert check.archive_doubts is None
    assert check.archive_looked_up_at == NOW
    # the search, the copy, the home page of the site
    assert archive.requests == 3


@pytest.mark.parametrize(
    ('mimetype', 'page', 'home', 'expected'),
    [
        ('application/pdf', None, None, ['file']),
        ('text/html', _page('Page introuvable'), None, ['soft_404']),
        ('text/html', _page('x', 'This domain is for sale'), None, ['parked']),
        ('text/html', _page('Casino en ligne'), None, ['title_changed']),
        # the home page of the site: its title with a language, or its text
        (
            'text/html',
            _page('Home it, Rhätische Bahn'),
            _page('Home, Rhätische Bahn'),
            ['home'],
        ),
        (
            'text/html',
            _page('Topo', '<p>' + 'Bienvenue au refuge. ' * 50 + '</p>'),
            _page('Refuge', '<p>' + 'Bienvenue au refuge. ' * 50 + '</p>'),
            ['home'],
        ),
        # the same title on every page, another text: no doubt
        (
            'text/html',
            _page('SAC Sektion Bodan', '<p>Läntahütte, 2090 m</p>'),
            _page('SAC Sektion Bodan', '<p>Willkommen</p>'),
            [],
        ),
    ],
)
def test_doubts(mimetype, page, home, expected):
    check = _link(first_title='Topo de la page Rhätische Bahn SAC Sektion Bodan')
    pages = {}
    if page:
        pages['id_/' + URL] = page
    if home:
        pages['id_/http://www.isere-annuaire.com/'] = home
    archive = _archive([], pages)
    found, _ = wayback.doubts(archive, URL, check, '20111117113400', mimetype)
    assert found == expected


def test_added_at(session, docs, user_ids):  # noqa: F811
    _write(session, docs.route1, f'voir {URL}')
    # not recorded, in no version: unknown
    for link in session.query(ExternalLink).filter(ExternalLink.url == URL):
        link.added_at = None
    session.flush()
    assert wayback.added_at(session, URL) is None
    added = datetime(2009, 7, 17, tzinfo=UTC)
    for link in session.query(ExternalLink).filter(ExternalLink.url == URL):
        link.added_at = added
    session.flush()
    assert wayback.added_at(session, URL) == added
    # another text links it later; the first one is not dated (its version
    # of 2005 holds it): its history counts, not only the later date
    update_version(
        docs.route1,
        user_ids['contributor'],
        'link',
        [UpdateType.LANG],
        [docs.route1.locales[0].lang],
    )
    written = session.query(HistoryMetaData).order_by(HistoryMetaData.id.desc())
    written.first().written_at = datetime(2005, 3, 1, tzinfo=UTC)
    _write(session, docs.waypoint1, f'voir {URL}')
    for link in session.query(ExternalLink).filter(ExternalLink.url == URL):
        if link.document_id == docs.route1.document_id:
            link.added_at = None
    session.flush()
    assert wayback.added_at(session, URL) == datetime(2005, 3, 1, tzinfo=UTC)


def _version(session, document, text, user_id, when):
    """A version of the document whose description is text, written then."""
    _write(session, document, text)
    lang = document.locales[0].lang
    update_version(document, user_id, 'text', [UpdateType.LANG], [lang])
    written = session.query(HistoryMetaData).order_by(HistoryMetaData.id.desc())
    written.first().written_at = when
    session.flush()


def test_added_at_whole_address_only(session, docs, user_ids):  # noqa: F811
    # a longer address first (/pierre-percee.htm2), the address in 2015
    user_id = user_ids['contributor']
    _version(
        session, docs.route1, f'voir {URL}2', user_id, datetime(2005, 1, 1, tzinfo=UTC)
    )
    when = datetime(2015, 1, 1, tzinfo=UTC)
    _version(session, docs.route1, f'voir {URL}.', user_id, when)
    for link in session.query(ExternalLink).filter(ExternalLink.url == URL):
        link.added_at = None
    session.flush()
    assert wayback.added_at(session, URL) == when


def test_added_at_history_before_a_later_record(session, docs, user_ids):  # noqa: F811
    # in a text since 2015, its record dated again later (its label changed
    # to the address of another site): the history counts
    when = datetime(2015, 1, 1, tzinfo=UTC)
    _version(session, docs.route1, f'voir {URL}', user_ids['contributor'], when)
    for link in session.query(ExternalLink).filter(ExternalLink.url == URL):
        link.added_at = datetime(2026, 12, 1, tzinfo=UTC)
    session.flush()
    assert wayback.added_at(session, URL) == when


def test_after_re_added_later_than_last_seen_fine():
    # no copy before the page was last seen fine: the first after it was
    # added again, not one of the days between
    archive = _archive(
        [('20261103000000', 'text/html'), ('20261106000000', 'text/html')]
    )
    check = _link(last_ok_at=datetime(2026, 11, 1, tzinfo=UTC))
    added = datetime(2026, 11, 5, tzinfo=UTC)
    assert wayback.choose(archive, URL, check, added)[0] == '20261106000000'
    assert wayback.choose(archive, URL, check, None)[0] == '20261103000000'


def test_page_text_of_unclosed_scripts():
    page = '<p>topo</p>' + '<script>x' * 20000
    assert wayback._text(page) == 'topo'
    assert wayback._text('<p>a</p><style>b</style><p>c</p>') == 'a c'


def test_look_up_keeps_a_decision_taken_meanwhile(session):
    chosen = 'https://web.archive.org/web/20150101000000/' + URL
    check = _link(archive_url=chosen, archive_review='validated', last_seen_at=NOW)
    session.add(check)
    session.flush()
    archive = _archive([('20111117113400', 'text/html')], {'id_/': _page('Topo')})
    wayback.look_up(session, archive, check, NOW)
    assert (check.archive_url, check.archive_looked_up_at) == (chosen, NOW)
    # no copy found either: the decision stays
    check.archive_review = 'refused'
    session.flush()
    wayback.look_up(session, _archive([]), check, NOW)
    assert (check.archive_url, check.archive_review) == (chosen, 'refused')


def _due(session, url, status, **kwargs):
    _check(session, url, status, **kwargs)
    check = session.get(LinkCheck, url)
    check.last_seen_at = NOW
    session.flush()


def test_due_lookups(session):
    _due(session, 'http://a.example/dead', 'dead')
    _due(session, 'http://a.example/parked', 'parked')
    _due(
        session,
        'http://a.example/failing-long',
        'failing',
        first_failure_at=NOW - timedelta(days=40),
    )
    _due(
        session,
        'http://a.example/failing-lately',
        'failing',
        first_failure_at=NOW - timedelta(days=3),
    )
    _due(session, 'http://a.example/ok', 'ok')
    _due(session, 'http://a.example/genuine', 'suspect', review='genuine')
    _due(session, 'http://a.example/decided', 'dead', archive_review='refused')
    _due(
        session,
        'http://a.example/no-copy-lately',
        'dead',
        archive_looked_up_at=NOW - timedelta(days=10),
    )
    _due(
        session,
        'http://a.example/no-copy-long-ago',
        'dead',
        archive_looked_up_at=NOW - timedelta(days=200),
    )
    _due(
        session,
        'http://a.example/copy',
        'dead',
        archive_looked_up_at=NOW - timedelta(days=200),
        archive_url='https://web.archive.org/web/20100101000000/http://a.example/copy',
    )
    # a video: never sent to the archive
    _due(session, 'https://www.youtube.com/watch?v=aaaaaaaaaaa', 'dead')
    _due(session, 'https://youtu.be/aaaaaaaaaaa', 'dead')
    _due(session, 'https://vimeo.com/1', 'dead')
    _due(session, 'https://www.dailymotion.com/video/x1', 'dead')
    _due(
        session,
        'http://a.example/to-a-video',
        'dead',
        final_url='https://m.YouTube.com/watch?v=aaaaaaaaaaa',
    )
    _due(session, 'http://notyoutube.com/dead', 'dead')
    urls = [check.url for check in wayback.due_lookups(session, NOW, 10)]
    assert urls == [
        'http://a.example/dead',
        'http://notyoutube.com/dead',
        'http://a.example/failing-long',
        'http://a.example/parked',
        'http://a.example/no-copy-long-ago',
    ]


def test_run_stops_when_refused(session, monkeypatch):
    _due(session, 'http://a.example/1', 'dead')
    _due(session, 'http://a.example/2', 'dead')
    archive = FakeArchive(lambda url, query: _cdx(status=429))
    assert wayback.run(session, NOW, 3, archive) == 1
    host = session.get(LinkHost, wayback.ARCHIVE_HOST)
    assert host.next_request_at == NOW + wayback.REFUSED_WAIT
    assert session.get(LinkCheck, 'http://a.example/1').archive_looked_up_at is None
    # nothing asked while waiting; then twice as long after a new refusal
    assert wayback.run(session, NOW, 3, archive) == 0
    later = NOW + timedelta(hours=2)
    wayback.run(session, later, 3, archive)
    assert host.next_request_at == later + 2 * wayback.REFUSED_WAIT


def test_run_records_no_copy(session):
    _due(session, 'http://a.example/1', 'dead')
    assert wayback.run(session, NOW, 3, _archive([])) == 1
    check = session.get(LinkCheck, 'http://a.example/1')
    assert (check.archive_url, check.archive_looked_up_at) == (None, NOW)


def test_checker_runs_the_lookups(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checker, 'network_ok', lambda: True)
    calls = []
    monkeypatch.setattr(
        wayback,
        'run',
        lambda session, now, lookups, archive: calls.append(lookups) or 0,
    )
    checker.run_in(session, 0, NOW)
    checker.run_in(session, 0, NOW, archive_lookups=3)
    assert calls == [3]


CAPTURED = 'https://web.archive.org/web/20100101000000/http://a.example/x'


def test_copies_checked_apart(session, docs):  # noqa: F811
    _write(session, docs.route1, f'[x]({CAPTURED}) [y](http://b.example/)')
    checker.sync_link_checks(session, NOW)
    assert session.get(LinkCheck, CAPTURED).status == 'unchecked'
    # not by the checks of the other links: by check_copies
    assert [check.url for check in checker.due_checks(session, NOW, 10)] == [
        'http://b.example/'
    ]
    assert [check.url for check in wayback.due_copies(session, NOW, 10)] == [CAPTURED]
    # never looked up in the archive itself, even dead
    session.get(LinkCheck, CAPTURED).status = 'dead'
    session.get(LinkCheck, CAPTURED).last_seen_at = NOW
    session.flush()
    assert wayback.due_lookups(session, NOW, 10) == []


def _shown(final_url, status=200):
    return f.Answer(url=CAPTURED, urls=[CAPTURED, final_url], http_status=status)


@pytest.mark.parametrize(
    ('url', 'final_url', 'status', 'expected'),
    [
        (CAPTURED, CAPTURED, 200, True),
        # the closest capture, https, www.: the same copy
        (
            CAPTURED,
            'https://web.archive.org/web/20100215000000/https://www.a.example/x/',
            200,
            True,
        ),
        # months away: another capture (the one chosen is gone)
        (
            CAPTURED,
            'https://web.archive.org/web/20120101000000/http://a.example/x',
            200,
            False,
        ),
        # another page
        (
            CAPTURED,
            'https://web.archive.org/web/20100101000000/http://a.example/',
            200,
            False,
        ),
        # not archived, excluded
        (CAPTURED, CAPTURED, 404, False),
        (CAPTURED, CAPTURED, 403, False),
        # an address without its 14 digits: any page of the archive
        (
            'https://web.archive.org/web/2010/http://a.example/x',
            'https://web.archive.org/web/20100101000000/http://a.example/x',
            200,
            True,
        ),
        (
            'https://web.archive.org/web/2010/http://a.example/x',
            'https://archive.org/',
            200,
            False,
        ),
        # but a shortened one of another page
        (
            'https://web.archive.org/web/2010/http://a.example/x',
            'https://web.archive.org/web/20100101000000/http://a.example/y',
            200,
            False,
        ),
        # the default port, the host in capitals: the same copy
        (
            'https://web.archive.org:443/web/20100101000000/http://a.example/x',
            'https://WEB.archive.org:443/web/20100101000000/http://a.example/x',
            200,
            True,
        ),
        (
            'https://web.archive.org:443/web/20100101000000/http://a.example/x',
            'https://web.archive.org/web/20150101000000/http://a.example/x',
            200,
            False,
        ),
        # a page of the archive that is no copy: shown when it answers
        ('https://web.archive.org/', 'https://web.archive.org/', 200, True),
    ],
)
def test_shows_copy(url, final_url, status, expected):
    answer = f.Answer(url=url, urls=[url, final_url], http_status=status)
    assert wayback.shows_copy(url, answer) is expected


def _copy(session, **kwargs):
    _check(session, CAPTURED, kwargs.pop('status', 'unchecked'), **kwargs)
    check = session.get(LinkCheck, CAPTURED)
    check.next_check_at = None
    session.flush()
    return check


def _archive_answering(final_url, status=200):
    return FakeArchive(
        lambda url, query: f.Answer(
            url=url, urls=[url, final_url], http_status=status, title='Voie'
        )
    )


def test_check_copies_shown(session):
    check = _copy(session)
    archive = _archive_answering(
        'https://web.archive.org/web/20100102000000/http://a.example/x'
    )
    checker.check_copies(session, archive, NOW)
    assert archive.asked == [CAPTURED]
    assert (check.status, check.last_ok_at, check.final_url) == ('ok', NOW, None)
    # again after years
    assert check.next_check_at > NOW + 4 * timedelta(days=365)
    # never credited (as Wikipedia)
    assert rel.credited_urls(session, [CAPTURED], NOW) == set()
    assert not rel.is_credited(check, None, NOW)


def test_check_copies_lost(session):
    check = _copy(session, status='ok', last_ok_at=NOW - timedelta(days=2000))
    archive = _archive_answering(CAPTURED, status=403)
    for days in (0, 10, 20):
        checker.check_copies(session, archive, NOW + timedelta(days=days))
    # dead after failing weeks apart, as any link: to fix by hand
    assert (check.status, check.http_status, check.failures) == ('dead', 403, 3)


def test_check_copies_other_capture(session):
    check = _copy(session)
    archive = _archive_answering(
        'https://web.archive.org/web/20150101000000/http://a.example/x'
    )
    checker.check_copies(session, archive, NOW)
    assert (check.status, check.error) == ('failing', wayback.OTHER_CAPTURE)


def test_check_copies_address_error(session):
    # an error of the address only (a port...): this copy fails, the archive
    # does not wait (the next copy, the lookups go on)
    check = _copy(session)
    archive = FakeArchive(
        lambda url, query: f.Answer(url=url, urls=[url], error=f.PORT)
    )
    checker.check_copies(session, archive, NOW)
    assert (check.status, check.error, check.failures) == ('failing', 'port', 1)
    host = session.get(LinkHost, wayback.ARCHIVE_HOST)
    assert host.next_request_at is None


@pytest.mark.parametrize(
    ('answer', 'refused'),
    [
        (f.Answer(url='', error=f.TIMEOUT), True),
        (f.Answer(url='', error=f.CONNECTION), True),
        (f.Answer(url='', http_status=429), True),
        (f.Answer(url='', http_status=503), True),
        (f.Answer(url='', error=f.PORT), False),
        (f.Answer(url='', error=f.TOO_MANY_REDIRECTS), False),
        (f.Answer(url='', http_status=404), False),
    ],
)
def test_archive_copy_refused(monkeypatch, answer, refused):
    monkeypatch.setattr(wayback, 'fetch', lambda url: answer)
    archive = wayback.Archive(pause=0)
    if refused:
        with pytest.raises(wayback.Refused):
            archive.copy(CAPTURED)
    else:
        assert archive.copy(CAPTURED) is answer


def test_check_copies_refused(session):
    check = _copy(session)
    archive = _archive_answering(CAPTURED, status=503)
    checker.check_copies(session, archive, NOW)
    assert (check.status, check.next_check_at) == ('unchecked', None)
    host = session.get(LinkHost, wayback.ARCHIVE_HOST)
    assert host.next_request_at == NOW + wayback.REFUSED_WAIT
    # nothing asked while waiting
    checker.check_copies(session, archive, NOW)
    assert len(archive.asked) == 1


def test_archive_never_to_check_by_hand(session):
    # the archive made us wait many times: its copies are not to check by hand
    session.add(LinkHost(host=wayback.ARCHIVE_HOST, inconclusive=9))
    session.add(LinkHost(host='refusing.example', inconclusive=9))
    session.flush()
    rows = dict(
        session.execute(
            select(LinkHost.host, _uncheckable).where(
                LinkHost.host.in_((wayback.ARCHIVE_HOST, 'refusing.example'))
            )
        ).all()
    )
    assert rows == {wayback.ARCHIVE_HOST: False, 'refusing.example': True}


def test_decided_links_not_forgotten(session):
    _check(session, 'http://a.example/kept', 'dead', archive_review='validated')
    _check(session, 'http://a.example/gone', 'dead')
    for url in ('http://a.example/kept', 'http://a.example/gone'):
        session.get(LinkCheck, url).last_seen_at = NOW - timedelta(days=200)
    session.flush()
    checker.sync_link_checks(session, NOW)
    session.expire_all()
    assert session.get(LinkCheck, 'http://a.example/kept') is not None
    assert session.get(LinkCheck, 'http://a.example/gone') is None


OLD = 'http://x.example/p'
COPY = 'https://web.archive.org/web/20110101000000/http://x.example/p'


@pytest.mark.parametrize(
    ('text', 'expected', 'count'),
    [
        # the target of a link; the label stays
        (f'[topo]({OLD})', f'[topo]({COPY})', 1),
        (f'<a href="{OLD}">a</a>', f'<a href="{COPY}">a</a>', 1),
        # written alone: the reader still sees the address
        (f'voir {OLD}.', f'voir [{OLD}]({COPY}).', 1),
        (f'<{OLD}>', f'[{OLD}]({COPY})', 1),
        (f'[{OLD}]({OLD})', f'[{OLD}]({COPY})', 1),
        # in the label of another link, another address, a copy already
        (f'[voir {OLD} ici](https://y.example/)', None, 0),
        (f'{OLD}/sub', None, 0),
        (f'[a]({COPY})', None, 0),
        # another capture of the page, written already: left as it is
        (
            f'[a]({OLD}) [b](https://web.archive.org/web/2009id_/{OLD})',
            f'[a]({COPY}) [b](https://web.archive.org/web/2009id_/{OLD})',
            1,
        ),
    ],
)
def test_archive_in_text(text, expected, count):
    assert archive_in_text(text, OLD, COPY) == (expected or text, count)


def test_unarchive_in_text():
    assert unarchive_in_text(f'voir [{OLD}]({COPY}) et [t]({COPY})', COPY, OLD) == (
        f'voir {OLD} et [t]({OLD})',
        2,
    )
