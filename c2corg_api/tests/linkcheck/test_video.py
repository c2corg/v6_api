import json
from datetime import UTC, datetime, timedelta

import pytest

from c2corg_api.linkcheck import fetch as f
from c2corg_api.linkcheck import video as v
from c2corg_api.markdown import video as m
from c2corg_api.models import DBSession
from c2corg_api.models.video_check import GONE, OK, RESTRICTED, UNCHECKED, VideoCheck
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.markdown import update_text_references

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)

YT = 'dQw4w9WgXcQ'


def test_info_url():
    assert v.info_url(m.YOUTUBE, YT) == (
        'https://www.youtube.com/oembed?format=json&url='
        f'https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D{YT}'
    )
    assert v.info_url(m.VIMEO, '123456/abcdef1234') == (
        'https://vimeo.com/api/oembed.json?width=640&url='
        'https%3A%2F%2Fvimeo.com%2F123456%2Fabcdef1234'
    )
    assert v.info_url(m.DAILYMOTION, 'x1ach5z').startswith(
        'https://api.dailymotion.com/video/x1ach5z?fields=title,'
    )


def test_player_url():
    assert v.player_url('123456') == 'https://player.vimeo.com/video/123456?dnt=1'
    # an unlisted video: its hash
    assert v.player_url('123456/abcdef1234') == (
        'https://player.vimeo.com/video/123456?h=abcdef1234&dnt=1'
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
            m.YOUTUBE,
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
            m.VIMEO,
            _json(
                {
                    'title': 'Descente',
                    'author_name': 'Julie B.',
                    'duration': 118,
                    'width': 640,
                    'height': 1138,
                }
            ),
            v.Info(
                OK,
                title='Descente',
                author_name='Julie B.',
                duration=118,
                aspect_ratio=0.5624,
            ),
        ),
        # a shape out of bounds, or no size: no shape
        (
            m.VIMEO,
            _json({'title': 'Descente', 'width': 640, 'height': 10}),
            v.Info(OK, title='Descente'),
        ),
        (
            m.VIMEO,
            _json({'title': 'Descente', 'width': '640', 'height': 360}),
            v.Info(OK, title='Descente'),
        ),
        # YouTube gives a Short the shape of a landscape video: not kept
        (
            m.YOUTUBE,
            _json({'title': 'Short', 'width': 200, 'height': 113}),
            v.Info(OK, title='Short'),
        ),
        # an address that is no web page is not kept
        (
            m.VIMEO,
            _json({'title': 'Descente', 'author_url': 'javascript:alert(1)'}),
            v.Info(OK, title='Descente'),
        ),
        (
            m.DAILYMOTION,
            _json(
                {
                    'title': 'Film sur l’ouverture',
                    'owner.screenname': 'Antoine',
                    'owner.url': 'https://www.dailymotion.com/antoine',
                    'thumbnail_480_url': 'https://s1.dmcdn.net/v/x/x480',
                    'duration': 2391,
                    'aspect_ratio': 0.5625,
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
                aspect_ratio=0.5625,
            ),
        ),
        (m.DAILYMOTION, _json({'private': True}), v.Info(RESTRICTED)),
        (m.DAILYMOTION, _json({'allow_embed': False}), v.Info(RESTRICTED)),
        (m.DAILYMOTION, _json({'status': 'deleted'}), v.Info(GONE)),
        (m.YOUTUBE, _json({}, status=404), v.Info(GONE)),
        (m.YOUTUBE, _json({}, status=400), v.Info(GONE)),
        (m.YOUTUBE, _json({}, status=401), v.Info(RESTRICTED)),
        (m.VIMEO, _json({}, status=403), v.Info(RESTRICTED)),
        # no answer: asked again later
        (m.YOUTUBE, _json({}, status=429), None),
        (m.YOUTUBE, _json({}, status=503), None),
        (m.YOUTUBE, f.Answer(url='https://example.com/', error=f.TIMEOUT), None),
        (
            m.YOUTUBE,
            f.Answer(url='https://example.com/', http_status=200, text='<html>'),
            None,
        ),
    ],
)
def test_read_answer(provider, answer, info):
    assert v.read_answer(provider, answer) == info


@pytest.mark.parametrize(
    ('answer', 'info'),
    [
        # private, or its author refuses the players of other sites
        (_json({}, status=403), v.Info(RESTRICTED)),
        (_json({}, status=404), v.Info(GONE)),
        # a video it plays: oEmbed and it are asked again tomorrow
        (_json({}, status=200), None),
        (_json({}, status=503), None),
        (f.Answer(url='https://example.com/', error=f.TIMEOUT), None),
    ],
)
def test_read_player_answer(answer, info):
    assert v.read_player_answer(answer) == info


@pytest.mark.parametrize(
    ('oembed', 'player', 'status', 'requests'),
    [
        # oEmbed answers 404 for a private video as for a deleted one
        (404, 403, RESTRICTED, 2),
        (404, 404, GONE, 2),
        # the player is asked after a 404 of oEmbed only
        (403, None, RESTRICTED, 1),
    ],
)
def test_check_vimeo(monkeypatch, oembed, player, status, requests):
    answers = {v.info_url(m.VIMEO, '123456'): _json({}, status=oembed)}
    if player:
        answers[v.player_url('123456')] = _json({}, status=player)
    asked = []

    def fetch(url, read_body=True):
        asked.append(url)
        return answers[url]

    monkeypatch.setattr(v, 'fetch', fetch)
    video = _video(provider=m.VIMEO, video_id='123456')
    assert v.check_video(video, NOW) == requests
    assert asked == list(answers)
    assert video.status == status
    # the status of the answer that decided
    assert video.http_status == (player or oembed)


def _video(**values):
    video = VideoCheck(provider=m.YOUTUBE, video_id=YT, status=UNCHECKED)
    for name, value in values.items():
        setattr(video, name, value)
    return video


def test_apply_ok_then_gone():
    video = _video()
    info = v.Info(OK, title='Topo', duration=60, aspect_ratio=1.7778)
    v.apply(video, info, _json({}), NOW)
    assert (video.status, video.title, video.duration) == (OK, 'Topo', 60)
    assert video.aspect_ratio == 1.7778
    assert video.checked_at == NOW
    # asked again within the 30 days of the rule of YouTube
    assert NOW + timedelta(days=20) <= video.next_check_at <= NOW + timedelta(days=30)

    later = NOW + timedelta(days=25)
    v.apply(video, v.Info(GONE), _json({}, status=404), later)
    assert (video.status, video.title, video.duration) == (GONE, None, None)
    assert video.aspect_ratio is None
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
        v.info_url(m.YOUTUBE, YT): _json(YOUTUBE_ANSWER),
        v.info_url(m.VIMEO, '123456'): _json({}, status=404),
        v.player_url('123456'): _json({}, status=404),
        v.info_url(m.DAILYMOTION, 'x1ach5z'): _json({'private': True}),
    }
    asked = []

    def fetch(url, read_body=True):
        asked.append(url)
        return answers[url]

    monkeypatch.setattr(v, 'fetch', fetch)
    assert v.run_in(DBSession, 10, NOW) == 4
    assert sorted(asked) == sorted(answers)

    session.expire_all()
    videos = {
        (video.provider, video.video_id): (video.status, video.title)
        for video in session.query(VideoCheck)
    }
    assert videos == {
        (m.YOUTUBE, YT): (OK, 'Arête des Cosmiques, traverse'),
        (m.VIMEO, '123456'): (GONE, None),
        (m.DAILYMOTION, 'x1ach5z'): (RESTRICTED, None),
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
    odd = session.get(VideoCheck, (m.YOUTUBE, YT))
    assert odd.status == UNCHECKED
    assert odd.next_check_at.astimezone(UTC) == NOW + v.RETRY_INTERVAL
    assert session.get(VideoCheck, (m.VIMEO, '123456')).status == OK


def test_an_overlong_id_is_not_kept(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v, 'network_ok', lambda: False)
    overlong = '1' * (v.MAX_VIDEO_ID + 1)
    assert m.parse(f'https://vimeo.com/{overlong}')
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
    assert session.get(VideoCheck, (m.YOUTUBE, YT)).title is not None
    v.run_in(DBSession, 10, NOW + timedelta(days=31))
    session.expire_all()
    video = session.get(VideoCheck, (m.YOUTUBE, YT))
    assert (video.status, video.title, video.author_name) == (OK, None, None)


def test_a_run_stops_at_its_requests(session, docs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(v.time, 'sleep', lambda s: None)
    monkeypatch.setattr(v, 'network_ok', lambda: True)
    _write(
        session,
        docs.route1,
        '[a](https://vimeo.com/1) [b](https://vimeo.com/2) [c](https://vimeo.com/3)',
    )
    # oEmbed and the player asked for each: two requests a video
    monkeypatch.setattr(v, 'fetch', lambda url, read_body=True: _json({}, status=404))
    # the video begun goes to its end, no other one is begun
    assert v.run_in(DBSession, 3, NOW) == 4
    session.expire_all()
    statuses = sorted(video.status for video in session.query(VideoCheck))
    assert statuses == sorted([GONE, GONE, UNCHECKED])
