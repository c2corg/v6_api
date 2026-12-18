import pytest

from c2corg_api.markdown import get_text_references, parse_code
from c2corg_api.markdown import video as m
from c2corg_api.markdown.video import VideoRef, parse

YT = 'dQw4w9WgXcQ'


@pytest.mark.parametrize(
    ('url', 'ref'),
    [
        (f'https://www.youtube.com/watch?v={YT}', m.VideoRef(m.YOUTUBE, YT)),
        # what the share buttons add is no part of the video
        (
            f'https://youtu.be/{YT}?si=Abc123xyz&feature=shared',
            m.VideoRef(m.YOUTUBE, YT),
        ),
        (
            f'http://www.youtube.com/watch?app=desktop&v={YT}&feature=youtu.be',
            m.VideoRef(m.YOUTUBE, YT),
        ),
        (
            f'https://m.youtube.com/watch?v={YT}&list=LL&index=24',
            m.VideoRef(m.YOUTUBE, YT),
        ),
        (f'https://fr.youtube.com/watch?v={YT}', m.VideoRef(m.YOUTUBE, YT)),
        (f'https://www.youtube.com/shorts/{YT}', m.VideoRef(m.YOUTUBE, YT)),
        (f'https://www.youtube.com/embed/{YT}', m.VideoRef(m.YOUTUBE, YT)),
        (f'http://www.youtube.com/v/{YT}', m.VideoRef(m.YOUTUBE, YT)),
        (f'https://www.youtube-nocookie.com/embed/{YT}', m.VideoRef(m.YOUTUBE, YT)),
        # where it starts
        (
            f'https://www.youtube.com/watch?v={YT}&t=663s',
            m.VideoRef(m.YOUTUBE, YT, 663),
        ),
        (f'https://youtu.be/{YT}?t=1m30s', m.VideoRef(m.YOUTUBE, YT, 90)),
        (
            f'https://www.youtube.com/watch?v={YT}#t=1h2m3s',
            m.VideoRef(m.YOUTUBE, YT, 3723),
        ),
        (f'https://www.youtube.com/embed/{YT}?start=45', m.VideoRef(m.YOUTUBE, YT, 45)),
        (
            f'https://www.youtube.com/watch?v={YT}&time_continue=12',
            m.VideoRef(m.YOUTUBE, YT, 12),
        ),
        # no video
        ('https://www.youtube.com/', None),
        ('https://www.youtube.com/user/romainisnart', None),
        ('https://www.youtube.com/@c2corg', None),
        ('https://www.youtube.com/watch?v=short', None),
        ('https://youtu.be/', None),
        # Vimeo, with the hash of an unlisted video
        ('https://vimeo.com/26475347', m.VideoRef(m.VIMEO, '26475347')),
        (
            'https://vimeo.com/111917309?utm_source=email&email_id=Y2xpcF9',
            m.VideoRef(m.VIMEO, '111917309'),
        ),
        (
            'https://vimeo.com/123456/abcdef1234',
            m.VideoRef(m.VIMEO, '123456/abcdef1234'),
        ),
        (
            'https://player.vimeo.com/video/123456?h=abcdef1234',
            m.VideoRef(m.VIMEO, '123456/abcdef1234'),
        ),
        ('https://vimeo.com/channels/staffpicks/123456', m.VideoRef(m.VIMEO, '123456')),
        ('https://vimeo.com/123456#t=1m2s', m.VideoRef(m.VIMEO, '123456', 62)),
        ('https://vimeo.com/guidesmontblanc', None),
        # Dailymotion
        (
            'https://www.dailymotion.com/video/x1ach5z',
            m.VideoRef(m.DAILYMOTION, 'x1ach5z'),
        ),
        (
            'http://www.dailymotion.com/video/x1ach5z_film-ouverture_sport?start=3',
            m.VideoRef(m.DAILYMOTION, 'x1ach5z', 3),
        ),
        ('http://dai.ly/a4MmoZ', m.VideoRef(m.DAILYMOTION, 'a4MmoZ')),
        ('https://www.dailymotion.com/guidesmontblanc', None),
        # elsewhere
        ('https://example.com/watch?v=dQw4w9WgXcQ', None),
        ('ftp://youtu.be/dQw4w9WgXcQ', None),
        ('not an address', None),
    ],
)
def test_parse(url, ref):
    assert m.parse(url) == ref


@pytest.mark.parametrize(
    ('ref', 'url'),
    [
        (m.VideoRef(m.YOUTUBE, YT), f'https://www.youtube.com/watch?v={YT}'),
        (m.VideoRef(m.YOUTUBE, YT, 90), f'https://www.youtube.com/watch?v={YT}&t=90'),
        (
            m.VideoRef(m.VIMEO, '123456/abcdef1234'),
            'https://vimeo.com/123456/abcdef1234',
        ),
        (m.VideoRef(m.VIMEO, '123456', 62), 'https://vimeo.com/123456#t=62s'),
        (
            m.VideoRef(m.DAILYMOTION, 'x1ach5z', 3),
            'https://www.dailymotion.com/video/x1ach5z?start=3',
        ),
    ],
)
def test_canonical(ref, url):
    assert m.canonical(ref) == url
    # read back the same
    assert m.parse(url) == ref


def test_external_urls_are_canonical():
    _, _, urls = get_text_references(
        '[Vidéo](https://www.youtube.com/watch?v=dQw4w9WgXcQ&si=x)\n'
        'https://youtu.be/dQw4w9WgXcQ?t=5\n'
        '[video]https://dai.ly/x5b5r49[/video]'
    )
    assert urls == {
        'https://www.youtube.com/watch?v=dQw4w9WgXcQ': 'Vidéo',
        'https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5': None,
        'https://www.dailymotion.com/video/x5b5r49': None,
    }


def test_no_player():
    cooked = parse_code('[video]https://www.youtube.com/watch?v=dQw4w9WgXcQ[/video]')
    assert 'iframe' not in cooked
    assert 'c2c:form="embed"' in cooked


def test_an_oversized_start_is_no_start():
    # int() refuses more than 4300 digits: the link stays a video, its start
    # left out, and the text is cooked
    url = 'https://www.youtube.com/watch?v=3xMk3RNSbcc&t=' + '9' * 5000
    assert parse(url) == VideoRef('youtube', '3xMk3RNSbcc')
    assert 'c2c:start' not in parse_code(f'[a]({url})')
    assert get_text_references(f'[a]({url})')[2] == {
        'https://www.youtube.com/watch?v=3xMk3RNSbcc': 'a'
    }


@pytest.mark.parametrize(
    ('start', 'kept'), [('277h', '997200'), ('278h', None), ('999999', '999999')]
)
@pytest.mark.parametrize(
    'text',
    [
        '[video]https://youtu.be/3xMk3RNSbcc?t={}[/video]',
        '[a](https://youtu.be/3xMk3RNSbcc?t={})',
    ],
)
def test_a_start_too_late_is_no_start_whatever_the_form(text, start, kept):
    # the canonical address holds the start in seconds, read again: a start
    # it could not hold is left out in both forms
    cooked = parse_code(text.format(start))
    if kept:
        assert f'c2c:start="{kept}"' in cooked
    else:
        assert 'c2c:start' not in cooked


@pytest.mark.parametrize(
    ('text', 'form'),
    [
        ('[video]https://youtu.be/3xMk3RNSbcc[/video]', 'embed'),
        ('[video]https://youtu.be/3xMk3RNSbcc[/video]  \nnext', 'embed'),
        ('[video]https://youtu.be/3xMk3RNSbcc[/video] after', 'link'),
        ('before [video]https://youtu.be/3xMk3RNSbcc[/video]', 'link'),
    ],
)
def test_embed_only_alone_on_its_line(text, form):
    assert f'c2c:form="{form}"' in parse_code(text)
