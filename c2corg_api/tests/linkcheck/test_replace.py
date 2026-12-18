from urllib.parse import urlsplit

import pytest

from c2corg_api.linkcheck import classify as c
from c2corg_api.linkcheck import fetch as f
from c2corg_api.linkcheck import replace as r
from c2corg_api.models.link_check import LinkCheck


@pytest.mark.parametrize(
    ('text', 'expected', 'count'),
    [
        ('[a](http://a.example/x)', '[a](https://b.example/x)', 1),
        ('<http://a.example/x> et http://a.example/x.', None, 2),
        ('voir http://a.example/x, puis http://a.example/x!', None, 2),
        ('http://a.example/x\nhttp://a.example/x', None, 2),
        ('[x]: http://a.example/x "titre"', None, 1),
        # another address starting the same: untouched
        ('http://a.example/x/y http://a.example/xy http://a.example/x.html', None, 0),
        ('http://a.example/x?b=1 http://a.example/x#c', None, 0),
        ('http://a.example/x.pdf', None, 0),
    ],
)
def test_replace_in_text(text, expected, count):
    replaced, n = r.replace_in_text(text, 'http://a.example/x', 'https://b.example/x')
    assert n == count
    if expected is not None:
        assert replaced == expected
    if not count:
        assert replaced == text


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('see http://a.example/A_(b) here', 'see https://b.example/A_(b) here'),
        ('[topo](http://a.example/A_(b))', '[topo](https://b.example/A_(b))'),
        ('<http://a.example/A_(b)>', '<https://b.example/A_(b)>'),
        ('(see http://a.example/A_(b)).', '(see https://b.example/A_(b)).'),
    ],
)
def test_replace_in_text_parentheses(text, expected):
    # an address with parentheses in pairs (a Wikipedia page), both ways
    old, new = 'http://a.example/A_(b)', 'https://b.example/A_(b)'
    assert r.replace_in_text(text, old, new) == (expected, 1)


def _check(status='moved', review=None, final_url='https://a.example/y', **kwargs):
    return LinkCheck(
        url='http://a.example/x',
        host='a.example',
        status=status,
        review=review,
        final_url=final_url,
        **kwargs,
    )


@pytest.mark.parametrize(
    ('check', 'replaceable'),
    [
        (_check(), True),
        # http -> https, www...: ok, all the same
        (_check('ok', final_url='https://a.example/x'), True),
        (_check('ok', final_url=None), False),
        (_check('offsite'), False),
        (_check('offsite', 'genuine'), True),
        (_check('moved', 'gone'), False),
        (_check('moved', 'taken_over'), False),
        (_check('failing'), False),
        (_check('suspect', 'genuine'), False),
    ],
)
def test_can_replace(check, replaceable):
    assert r.can_replace(check) is replaceable


def _answer(statuses, urls, title='Topo', **kwargs):
    return f.Answer(
        url=urls[0],
        urls=urls,
        statuses=statuses,
        http_status=statuses[-1] if statuses else None,
        content_type='text/html',
        title=title,
        **kwargs,
    )


OLD = 'http://a.example/x'


@pytest.mark.parametrize(
    ('check', 'answer', 'result'),
    [
        (
            _check(),
            _answer([301, 200], [OLD, 'https://a.example/y']),
            'https://a.example/y',
        ),
        (
            _check(),
            _answer(
                [301, 308, 200], [OLD, 'https://a.example/x', 'https://a.example/y']
            ),
            'https://a.example/y',
        ),
        (_check(), _answer([302, 200], [OLD, 'https://a.example/y']), r.TEMPORARY),
        (
            _check(),
            _answer(
                [301, 307, 200], [OLD, 'https://a.example/x', 'https://a.example/y']
            ),
            r.TEMPORARY,
        ),
        (_check(), _answer([200], [OLD]), r.NOT_REDIRECTED),
        (_check(), _answer([301, 404], [OLD, 'https://a.example/y']), r.NOT_ANSWERING),
        (
            _check(),
            _answer([301], [OLD, 'https://a.example/y'], error='timeout'),
            r.NOT_ANSWERING,
        ),
        # to the home page, a login page, another site
        (_check(), _answer([301, 200], [OLD, 'https://a.example/']), r.NOT_THE_PAGE),
        (
            _check(),
            _answer([301, 200], [OLD, 'https://a.example/login']),
            r.NOT_THE_PAGE,
        ),
        (_check(), _answer([301, 200], [OLD, 'https://b.example/y']), r.NOT_THE_PAGE),
        # another site, reviewed genuine
        (
            _check('offsite', 'genuine', final_url='https://b.example/y'),
            _answer([301, 200], [OLD, 'https://b.example/y']),
            'https://b.example/y',
        ),
        # a fragment kept
        (
            LinkCheck(
                url=OLD + '#topo', host='a.example', status='moved', final_url='x'
            ),
            _answer([301, 200], [OLD + '#topo', 'https://a.example/y']),
            'https://a.example/y#topo',
        ),
        # parentheses in pairs: written whole in a text (a Wikipedia page)
        (
            _check(),
            _answer([301, 200], [OLD, 'https://a.example/a_(b)']),
            'https://a.example/a_(b)',
        ),
        (_check(), _answer([301, 200], [OLD, 'https://a.example/a(b']), r.UNUSABLE),
        (_check(), _answer([301, 200], [OLD, 'https://a.example/a)b']), r.UNUSABLE),
        # a final period would be read as the end of the sentence
        (_check(), _answer([301, 200], [OLD, 'https://a.example/a_(b).']), r.UNUSABLE),
        (_check(), _answer([301, 200], [OLD, 'https://a.example/a.']), r.UNUSABLE),
    ],
)
def test_new_address(check, answer, result):
    try:
        assert r.new_address(check, answer) == result
    except ValueError as e:
        assert str(e) == result


def test_new_address_temporary_accepted():
    # blogspot.fr -> blogspot.com: a 302, the new address confirmed by hand
    answer = _answer([302, 200], [OLD, 'https://a.example/y'])
    assert r.new_address(_check(), answer, temporary=True) == 'https://a.example/y'
    # still a page that answers, still redirected
    with pytest.raises(ValueError, match=r.NOT_ANSWERING):
        r.new_address(_check(), _answer([302, 404], [OLD, 'https://a.example/y']), True)
    with pytest.raises(ValueError, match=r.NOT_REDIRECTED):
        r.new_address(_check(), _answer([200], [OLD]), temporary=True)
    with pytest.raises(ValueError, match=r.NOT_THE_PAGE):
        r.new_address(_check(), _answer([302, 200], [OLD, 'https://a.example/']), True)


def test_permanently_moved():
    assert _answer([301, 308, 200], [OLD, OLD, OLD]).permanently_moved
    assert not _answer([200], [OLD]).permanently_moved
    assert not _answer([301, 302, 200], [OLD, OLD, OLD]).permanently_moved


SEARCH = 'https://www.google.com/search?q=git+for+dummies'
CONSENT = 'https://consent.google.com/ml?continue=https://www.google.com/search'


@pytest.mark.parametrize(
    ('urls', 'final_url'),
    [
        # back from the consent page of Google: the marker is no address part
        ([SEARCH, CONSENT, SEARCH + '&ucbcb=1'], SEARCH),
        (
            [
                'https://maps.app.goo.gl/F9M9',
                'https://www.google.fr/maps/@44.3,6.1?entry=tts',
                'https://consent.google.fr/ml?continue=x',
                'https://www.google.fr/maps/@44.3,6.1?ucbcb=1&entry=tts',
            ],
            'https://www.google.fr/maps/@44.3,6.1?entry=tts',
        ),
        (
            [
                'https://youtube.com/x',
                'https://consent.youtube.com/m',
                'https://youtube.com/x?ucbcb=1',
            ],
            'https://youtube.com/x',
        ),
        # no consent page on the way: the address as it is
        (
            ['https://a.example/x', 'https://a.example/y?ucbcb=1'],
            'https://a.example/y?ucbcb=1',
        ),
        (['https://a.example/x?ucbcb=1'], 'https://a.example/x?ucbcb=1'),
    ],
)
def test_final_url_without_consent_marker(urls, final_url):
    answer = _answer([302] * (len(urls) - 1) + [200], urls)
    assert answer.final_url == final_url


def test_consent_page_only_is_no_redirection():
    # a link to a Google search: ok, nothing to replace (it was "moved")
    answer = _answer([302, 303, 200], [SEARCH, CONSENT, SEARCH + '&ucbcb=1'])
    assert c.classify(SEARCH, answer) == c.OK
    assert answer.final_url == SEARCH


@pytest.mark.parametrize('host', ['youtu.be', 'goo.gl', 'maps.app.goo.gl'])
def test_google_short_addresses_kept(host):
    check = LinkCheck(
        url=f'https://{host}/abc',
        host=host,
        status='ok',
        final_url='https://www.youtube.com/watch?v=abc&feature=youtu.be',
    )
    assert not r.can_replace(check)


@pytest.mark.parametrize(
    'url',
    [
        'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        'https://vimeo.com/8654134',
        'https://www.dailymotion.com/video/x28z33',
    ],
)
def test_videos_kept(url):
    # the texts link a video by its canonical address (markdown.video)
    check = LinkCheck(
        url=url,
        host=urlsplit(url).hostname,
        status='moved',
        final_url=url + '&x' if '?' in url else url + '/x',
    )
    assert not r.can_replace(check)


@pytest.mark.parametrize(
    ('url', 'other', 'same'),
    [
        ('http://a.example/x', 'https://a.example/x', True),
        ('https://www.a.example/x/', 'http://a.example/x', True),
        ('https://A.example/x', 'https://a.example/x', True),
        ('https://a.example/x', 'https://a.example/y', False),
        ('https://a.example/x', 'https://b.example/x', False),
        ('https://a.example/x?p=1', 'https://a.example/x?p=2', False),
        ('https://a.example/X', 'https://a.example/x', False),
        ('https://a.example/x', 'http://[', False),
    ],
)
def test_same_page(url, other, same):
    assert r.same_page(url, other) is same
