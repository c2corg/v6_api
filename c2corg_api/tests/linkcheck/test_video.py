import json
from datetime import UTC, datetime, timedelta

import pytest

from c2corg_api.linkcheck import fetch as f
from c2corg_api.linkcheck import video as v
from c2corg_api.models import DBSession
from c2corg_api.models.video_check import GONE, OK, RESTRICTED, UNCHECKED, VideoCheck
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.markdown import update_text_references

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)

YT = 'dQw4w9WgXcQ'


@pytest.mark.parametrize(
    ('url', 'ref'),
    [
        (f'https://www.youtube.com/watch?v={YT}', v.VideoRef(v.YOUTUBE, YT)),
        # what the share buttons add is no part of the video
        (
            f'https://youtu.be/{YT}?si=Abc123xyz&feature=shared',
            v.VideoRef(v.YOUTUBE, YT),
        ),
        (
            f'http://www.youtube.com/watch?app=desktop&v={YT}&feature=youtu.be',
            v.VideoRef(v.YOUTUBE, YT),
        ),
        (
            f'https://m.youtube.com/watch?v={YT}&list=LL&index=24',
            v.VideoRef(v.YOUTUBE, YT),
        ),
        (f'https://fr.youtube.com/watch?v={YT}', v.VideoRef(v.YOUTUBE, YT)),
        (f'https://www.youtube.com/shorts/{YT}', v.VideoRef(v.YOUTUBE, YT)),
        (f'https://www.youtube.com/embed/{YT}', v.VideoRef(v.YOUTUBE, YT)),
        (f'http://www.youtube.com/v/{YT}', v.VideoRef(v.YOUTUBE, YT)),
        (f'https://www.youtube-nocookie.com/embed/{YT}', v.VideoRef(v.YOUTUBE, YT)),
        # where it starts
        (
            f'https://www.youtube.com/watch?v={YT}&t=663s',
            v.VideoRef(v.YOUTUBE, YT, 663),
        ),
        (f'https://youtu.be/{YT}?t=1m30s', v.VideoRef(v.YOUTUBE, YT, 90)),
        (
            f'https://www.youtube.com/watch?v={YT}#t=1h2m3s',
            v.VideoRef(v.YOUTUBE, YT, 3723),
        ),
        (f'https://www.youtube.com/embed/{YT}?start=45', v.VideoRef(v.YOUTUBE, YT, 45)),
        (
            f'https://www.youtube.com/watch?v={YT}&time_continue=12',
            v.VideoRef(v.YOUTUBE, YT, 12),
        ),
        # no video
        ('https://www.youtube.com/', None),
        ('https://www.youtube.com/user/romainisnart', None),
        ('https://www.youtube.com/@c2corg', None),
        ('https://www.youtube.com/watch?v=short', None),
        ('https://youtu.be/', None),
        # Vimeo, with the hash of an unlisted video
        ('https://vimeo.com/26475347', v.VideoRef(v.VIMEO, '26475347')),
        (
            'https://vimeo.com/111917309?utm_source=email&email_id=Y2xpcF9',
            v.VideoRef(v.VIMEO, '111917309'),
        ),
        (
            'https://vimeo.com/123456/abcdef1234',
            v.VideoRef(v.VIMEO, '123456/abcdef1234'),
        ),
        (
            'https://player.vimeo.com/video/123456?h=abcdef1234',
            v.VideoRef(v.VIMEO, '123456/abcdef1234'),
        ),
        ('https://vimeo.com/channels/staffpicks/123456', v.VideoRef(v.VIMEO, '123456')),
        ('https://vimeo.com/123456#t=1m2s', v.VideoRef(v.VIMEO, '123456', 62)),
        ('https://vimeo.com/guidesmontblanc', None),
        # Dailymotion
        (
            'https://www.dailymotion.com/video/x1ach5z',
            v.VideoRef(v.DAILYMOTION, 'x1ach5z'),
        ),
        (
            'http://www.dailymotion.com/video/x1ach5z_film-ouverture_sport?start=3',
            v.VideoRef(v.DAILYMOTION, 'x1ach5z', 3),
        ),
        ('http://dai.ly/a4MmoZ', v.VideoRef(v.DAILYMOTION, 'a4MmoZ')),
        ('https://www.dailymotion.com/guidesmontblanc', None),
        # elsewhere
        ('https://example.com/watch?v=dQw4w9WgXcQ', None),
        ('ftp://youtu.be/dQw4w9WgXcQ', None),
        ('not an address', None),
    ],
)
def test_parse(url, ref):
    assert v.parse(url) == ref


@pytest.mark.parametrize(
    ('ref', 'url'),
    [
        (v.VideoRef(v.YOUTUBE, YT), f'https://www.youtube.com/watch?v={YT}'),
        (v.VideoRef(v.YOUTUBE, YT, 90), f'https://www.youtube.com/watch?v={YT}&t=90'),
        (
            v.VideoRef(v.VIMEO, '123456/abcdef1234'),
            'https://vimeo.com/123456/abcdef1234',
        ),
        (v.VideoRef(v.VIMEO, '123456', 62), 'https://vimeo.com/123456#t=62s'),
        (
            v.VideoRef(v.DAILYMOTION, 'x1ach5z', 3),
            'https://www.dailymotion.com/video/x1ach5z?start=3',
        ),
    ],
)
def test_canonical(ref, url):
    assert v.canonical(ref) == url
    # read back the same
    assert v.parse(url) == ref


def test_info_url():
    assert v.info_url(v.YOUTUBE, YT) == (
        'https://www.youtube.com/oembed?format=json&url='
        f'https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D{YT}'
    )
    assert v.info_url(v.VIMEO, '123456/abcdef1234') == (
        'https://vimeo.com/api/oembed.json?width=640&url='
        'https%3A%2F%2Fvimeo.com%2F123456%2Fabcdef1234'
    )
    assert v.info_url(v.DAILYMOTION, 'x1ach5z').startswith(
        'https://api.dailymotion.com/video/x1ach5z?fields=title,'
    )


def _json(data, status=200):
    return f.Answer(
        url='https://example.com/',
        http_status=status,
        content_type='application/json',
        text=json.dumps(data),
    )


YOUTUBE_ANSWER = {
    'title': '  Arête des Cosmiques,\n traverse ',
    'author_name': 'Lucie M.',
    'author_url': 'https://www.youtube.com/@luciem',
    'thumbnail_url': f'https://i.ytimg.com/vi/{YT}/hqdefault.jpg',
    'provider_name': 'YouTube',
}


@pytest.mark.parametrize(
    ('provider', 'answer', 'info'),
    [
        (
            v.YOUTUBE,
            _json(YOUTUBE_ANSWER),
            v.Info(
                OK,
                title='Arête des Cosmiques, traverse',
                author_name='Lucie M.',
                author_url='https://www.youtube.com/@luciem',
                thumbnail_url=f'https://i.ytimg.com/vi/{YT}/hqdefault.jpg',
            ),
        ),
        (
            v.VIMEO,
            _json({'title': 'Descente', 'author_name': 'Julie B.', 'duration': 118}),
            v.Info(OK, title='Descente', author_name='Julie B.', duration=118),
        ),
        # an address that is no web page is not kept
        (
            v.VIMEO,
            _json({'title': 'Descente', 'author_url': 'javascript:alert(1)'}),
            v.Info(OK, title='Descente'),
        ),
        (
            v.DAILYMOTION,
            _json(
                {
                    'title': 'Film sur l’ouverture',
                    'owner.screenname': 'Antoine',
                    'owner.url': 'https://www.dailymotion.com/antoine',
                    'thumbnail_480_url': 'https://s1.dmcdn.net/v/x/x480',
                    'duration': 2391,
                    'allow_embed': True,
                    'private': False,
                    'status': 'published',
                }
            ),
            v.Info(
                OK,
                title='Film sur l’ouverture',
                author_name='Antoine',
                author_url='https://www.dailymotion.com/antoine',
                thumbnail_url='https://s1.dmcdn.net/v/x/x480',
                duration=2391,
            ),
        ),
        (v.DAILYMOTION, _json({'private': True}), v.Info(RESTRICTED)),
        (v.DAILYMOTION, _json({'allow_embed': False}), v.Info(RESTRICTED)),
        (v.DAILYMOTION, _json({'status': 'deleted'}), v.Info(GONE)),
        (v.YOUTUBE, _json({}, status=404), v.Info(GONE)),
        (v.YOUTUBE, _json({}, status=400), v.Info(GONE)),
        (v.YOUTUBE, _json({}, status=401), v.Info(RESTRICTED)),
        (v.VIMEO, _json({}, status=403), v.Info(RESTRICTED)),
        # no answer: asked again later
        (v.YOUTUBE, _json({}, status=429), None),
        (v.YOUTUBE, _json({}, status=503), None),
        (v.YOUTUBE, f.Answer(url='https://example.com/', error=f.TIMEOUT), None),
        (
            v.YOUTUBE,
            f.Answer(url='https://example.com/', http_status=200, text='<html>'),
            None,
        ),
    ],
)
def test_read_answer(provider, answer, info):
    assert v.read_answer(provider, answer) == info


def _video(**values):
    video = VideoCheck(provider=v.YOUTUBE, video_id=YT, status=UNCHECKED)
    for name, value in values.items():
        setattr(video, name, value)
    return video


def test_apply_ok_then_gone():
    video = _video()
    v.apply(video, v.Info(OK, title='Topo', duration=60), _json({}), NOW)
    assert (video.status, video.title, video.duration) == (OK, 'Topo', 60)
    assert video.checked_at == NOW
    # asked again within the 30 days of the rule of YouTube
    assert NOW + timedelta(days=20) <= video.next_check_at <= NOW + timedelta(days=30)

    later = NOW + timedelta(days=25)
    v.apply(video, v.Info(GONE), _json({}, status=404), later)
    assert (video.status, video.title, video.duration) == (GONE, None, None)
    assert video.http_status == 404


def test_apply_no_answer():
    video = _video(status=OK, title='Topo', checked_at=NOW)
    answer = f.Answer(url='https://example.com/', error=f.TIMEOUT)
    later = NOW + timedelta(days=25)
    v.apply(video, None, answer, later)
    # what it said is kept, it is asked again tomorrow
    assert (video.status, video.title, video.error) == (OK, 'Topo', f.TIMEOUT)
    assert video.next_check_at <= later + timedelta(days=1.2)

    # not asked again for more than 30 days: not kept longer
    v.apply(video, None, answer, NOW + timedelta(days=31))
    assert (video.status, video.title) == (OK, None)


def _write(session, document, text):
    locale = document.locales[0]
    locale.description = text
    session.flush()
    update_text_references([locale])
    session.flush()


def test_run(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v.time, 'sleep', lambda s: None)
    monkeypatch.setattr(v, 'network_ok', lambda: True)
    # two addresses of one video, a collaborative and a personal document
    _write(
        session,
        docs.route1,
        f'[a](https://youtu.be/{YT}?si=x) [b](https://www.youtube.com/watch?v={YT}&t=30)'
        ' [c](https://vimeo.com/123456) [d](http://example.com/)',
    )
    _write(session, docs.outing1, '[e](https://www.dailymotion.com/video/x1ach5z)')
    answers = {
        v.info_url(v.YOUTUBE, YT): _json(YOUTUBE_ANSWER),
        v.info_url(v.VIMEO, '123456'): _json({}, status=404),
        v.info_url(v.DAILYMOTION, 'x1ach5z'): _json({'private': True}),
    }
    asked = []

    def fetch(url, read_body=True):
        asked.append(url)
        return answers[url]

    monkeypatch.setattr(v, 'fetch', fetch)
    assert v.run_in(DBSession, 10, NOW) == 3
    assert sorted(asked) == sorted(answers)

    session.expire_all()
    videos = {
        (video.provider, video.video_id): (video.status, video.title)
        for video in session.query(VideoCheck)
    }
    assert videos == {
        (v.YOUTUBE, YT): (OK, 'Arête des Cosmiques, traverse'),
        (v.VIMEO, '123456'): (GONE, None),
        (v.DAILYMOTION, 'x1ach5z'): (RESTRICTED, None),
    }

    # nothing due an hour later
    assert v.run_in(DBSession, 10, NOW + timedelta(hours=1)) == 0


def test_forget(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v, 'network_ok', lambda: False)
    _write(session, docs.route1, f'[a](https://youtu.be/{YT})')
    v.run_in(DBSession, 10, NOW)
    _write(session, docs.route1, 'no video any more')
    v.run_in(DBSession, 10, NOW + timedelta(days=29))
    assert session.query(VideoCheck).count() == 1
    v.run_in(DBSession, 10, NOW + timedelta(days=31))
    assert session.query(VideoCheck).count() == 0


def test_an_error_does_not_stop_the_run(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v.time, 'sleep', lambda s: None)
    monkeypatch.setattr(v, 'network_ok', lambda: True)
    _write(
        session,
        docs.route1,
        f'[a](https://youtu.be/{YT}) [c](https://vimeo.com/123456)',
    )

    def fetch(url, read_body=True):
        if 'youtube' in url:
            raise RuntimeError('odd answer')
        return _json({'title': 'Descente'})

    monkeypatch.setattr(v, 'fetch', fetch)
    v.run_in(DBSession, 10, NOW)

    session.expire_all()
    odd = session.get(VideoCheck, (v.YOUTUBE, YT))
    assert odd.status == UNCHECKED
    assert odd.next_check_at.astimezone(UTC) == NOW + v.RETRY_INTERVAL
    assert session.get(VideoCheck, (v.VIMEO, '123456')).status == OK


def test_an_overlong_id_is_not_kept(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v, 'network_ok', lambda: False)
    overlong = '1' * (v.MAX_VIDEO_ID + 1)
    assert v.parse(f'https://vimeo.com/{overlong}')
    _write(
        session,
        docs.route1,
        f'[a](https://vimeo.com/{overlong}) [b](https://youtu.be/{YT})',
    )
    # a failed insert would stop every run
    v.run_in(DBSession, 10, NOW)
    assert [video.video_id for video in session.query(VideoCheck)] == [YT]


def test_answers_expire_without_network(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v.time, 'sleep', lambda s: None)
    monkeypatch.setattr(v, 'network_ok', lambda: True)
    _write(session, docs.route1, f'[a](https://youtu.be/{YT})')
    monkeypatch.setattr(v, 'fetch', lambda url, read_body=True: _json(YOUTUBE_ANSWER))
    v.run_in(DBSession, 10, NOW)

    # the network down from then on: what YouTube said goes after 30 days
    monkeypatch.setattr(v, 'network_ok', lambda: False)
    v.run_in(DBSession, 10, NOW + timedelta(days=29))
    session.expire_all()
    assert session.get(VideoCheck, (v.YOUTUBE, YT)).title is not None
    v.run_in(DBSession, 10, NOW + timedelta(days=31))
    session.expire_all()
    video = session.get(VideoCheck, (v.YOUTUBE, YT))
    assert (video.status, video.title, video.author_name) == (OK, None, None)
