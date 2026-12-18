"""The credit of the videos (GET /videos)."""

import threading
from datetime import UTC, datetime

import pytest

from c2corg_api.linkcheck.fetch import Answer
from c2corg_api.models.video_check import GONE, OK, UNCHECKED, VideoCheck
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.views import cors_policy
from c2corg_api.web import videos as web_videos
from c2corg_api.web.videos import MAX_VIDEOS, parse_ids

VIDEOS = ('GET', '/videos')
THUMBNAIL = ('GET', '/videos/thumbnail')
JPEG = b'\xff\xd8\xff\xe0 a thumbnail'
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
YT = 'aqz-KE-bpKQ'


def _video(session, provider, video_id, status, **kwargs):
    session.add(
        VideoCheck(
            provider=provider,
            video_id=video_id,
            status=status,
            last_seen_at=NOW,
            **kwargs,
        )
    )
    session.flush()


@pytest.mark.usefixtures('client')
class TestVideos:
    @contract(VIDEOS)
    def test_credit(self, browser, session):
        _video(
            session,
            'vimeo',
            '76979871',
            OK,
            title='The New Vimeo Player',
            author_name='Vimeo',
            author_url='https://vimeo.com/staff',
            thumbnail_url='https://i.vimeocdn.com/video/1.jpg',
            duration=62,
            aspect_ratio=1.7778,
        )
        response = browser.get('/videos', params={'ids': 'vimeo:76979871'})
        check_snapshot('videos', response)
        assert response.json == {
            'videos': [
                {
                    'provider': 'vimeo',
                    'video_id': '76979871',
                    'status': 'ok',
                    'title': 'The New Vimeo Player',
                    'author_name': 'Vimeo',
                    'author_url': 'https://vimeo.com/staff',
                    'duration': 62,
                    'aspect_ratio': 1.7778,
                }
            ]
        }
        assert response.headers['Cache-Control'] == 'public, max-age=3600'
        assert response.headers['Vary'] == 'Origin'

    @contract(VIDEOS)
    def test_in_the_order_asked_known_ones_only(self, browser, session):
        _video(
            session, 'youtube', YT, OK, title='Big Buck Bunny', author_name='Blender'
        )
        _video(session, 'dailymotion', 'x28z33', GONE)
        _video(session, 'vimeo', '1', UNCHECKED)
        response = browser.get(
            '/videos',
            params={
                'ids': f'dailymotion:x28z33,vimeo:999,youtube:{YT},vimeo:1,'
                f'youtube:{YT},youtube:short,evil:x,youtube'
            },
        )
        videos = response.json['videos']
        assert [(v['provider'], v['video_id'], v['status']) for v in videos] == [
            ('dailymotion', 'x28z33', 'gone'),
            ('youtube', YT, 'ok'),
            ('vimeo', '1', 'unchecked'),
        ]
        assert videos[0]['title'] is None
        assert videos[1]['title'] == 'Big Buck Bunny'
        # YouTube's oEmbed gives no duration
        assert videos[1]['duration'] is None
        # a video that does not play keeps no shape
        assert videos[0]['aspect_ratio'] is None

    @contract(VIDEOS)
    def test_too_many(self, browser):
        ids = ','.join(f'vimeo:{n}' for n in range(MAX_VIDEOS + 1))
        response = browser.get('/videos', params={'ids': ids}, status=400)
        assert response.json['errors'][0]['name'] == 'ids'

    @contract(VIDEOS)
    def test_nothing_valid(self, browser):
        response = browser.get('/videos', params={'ids': 'evil:x'})
        assert response.json == {'videos': []}


@pytest.fixture
def cdn(monkeypatch):
    """The image servers of the sites: what each address gives, the addresses asked."""
    answers = {}
    asked = []

    def fetch(url, read_body=True, image=False, timeout=None, allowed=None):
        asked.append(url)
        assert image
        # the thumbnail hosts only, each redirection too
        assert allowed is web_videos._thumbnail_host
        return answers.get(url) or Answer(url=url, error='dns')

    monkeypatch.setattr(web_videos, 'fetch', fetch)
    return answers, asked


@pytest.mark.usefixtures('client')
class TestThumbnail:
    @contract(THUMBNAIL)
    def test_passed_on(self, browser, session, cdn):
        answers, asked = cdn
        address = f'https://i.ytimg.com/vi/{YT}/hqdefault.jpg'
        _video(session, 'youtube', YT, OK, thumbnail_url=address)
        answers[address] = Answer(
            url=address, http_status=200, content_type='image/jpeg', body=JPEG
        )
        response = browser.get('/videos/thumbnail', params={'id': f'youtube:{YT}'})
        assert response.body == JPEG
        assert response.content_type == 'image/jpeg'
        assert response.headers['Cache-Control'] == 'public, max-age=86400'
        assert response.headers['X-Content-Type-Options'] == 'nosniff'
        assert response.headers['Vary'] == 'Origin'
        assert asked == [address]

    @contract(THUMBNAIL)
    def test_not_a_video(self, browser, cdn):
        for id in ('evil:x', f'youtube:{YT},vimeo:1', ''):
            response = browser.get('/videos/thumbnail', params={'id': id}, status=400)
            assert response.json['errors'][0]['name'] == 'id'
        assert cdn[1] == []

    @contract(THUMBNAIL)
    def test_nothing_to_show(self, browser, session, cdn):
        _video(session, 'vimeo', '1', UNCHECKED)
        _video(session, 'vimeo', '2', GONE)
        # an address not on the image servers of the site is never asked
        _video(session, 'vimeo', '3', OK, thumbnail_url='https://evil.example/1.jpg')
        _video(session, 'vimeo', '4', OK, thumbnail_url='http://i.vimeocdn.com/1.jpg')
        _video(session, 'vimeo', '5', OK)
        for video_id in ('999', '1', '2', '3', '4', '5'):
            browser.get(
                '/videos/thumbnail', params={'id': f'vimeo:{video_id}'}, status=404
            )
        assert cdn[1] == []

    @contract(THUMBNAIL)
    def test_the_site_does_not_give_it(self, browser, session, cdn):
        answers, asked = cdn
        base = 'https://i.vimeocdn.com/video/'
        cases = {
            # no answer, an error, too large (no body), not an image
            '1': None,
            '2': Answer(url=base + '2', http_status=404, content_type='text/html'),
            '3': Answer(url=base + '3', http_status=200, content_type='image/jpeg'),
            '4': Answer(
                url=base + '4', http_status=200, content_type='text/html', body=b'<p>'
            ),
        }
        for video_id, answer in cases.items():
            _video(session, 'vimeo', video_id, OK, thumbnail_url=base + video_id)
            if answer:
                answers[base + video_id] = answer
            browser.get(
                '/videos/thumbnail', params={'id': f'vimeo:{video_id}'}, status=502
            )
        assert len(asked) == 4

    @contract(THUMBNAIL)
    def test_pages_of_other_sites(self, browser, session, cdn, monkeypatch):
        answers, asked = cdn
        monkeypatch.setitem(cors_policy, 'origins', ('https://www.camptocamp.org',))
        address = f'https://i.ytimg.com/vi/{YT}/hqdefault.jpg'
        _video(session, 'youtube', YT, OK, thumbnail_url=address)
        answers[address] = Answer(
            url=address, http_status=200, content_type='image/jpeg', body=JPEG
        )
        params = {'id': f'youtube:{YT}'}
        for referer in ('https://evil.example/page', 'not an address'):
            browser.get(
                '/videos/thumbnail',
                params=params,
                headers={'Referer': referer},
                status=403,
            )
        assert asked == []
        # a page of the site, or no Referer at all (privacy settings)
        browser.get(
            '/videos/thumbnail',
            params=params,
            headers={'Referer': 'https://www.camptocamp.org/outings/1/fr'},
        )
        browser.get('/videos/thumbnail', params=params)
        assert len(asked) == 2

    @contract(THUMBNAIL)
    def test_too_many_at_once(self, browser, session, cdn, monkeypatch):
        answers, asked = cdn
        address = 'https://i.vimeocdn.com/video/1'
        _video(session, 'vimeo', '1', OK, thumbnail_url=address)
        answers[address] = Answer(
            url=address, http_status=200, content_type='image/jpeg', body=JPEG
        )
        # every fetch slot taken: an answer at once, nothing asked
        monkeypatch.setattr(web_videos, '_thumbnail_fetches', threading.Semaphore(0))
        response = browser.get(
            '/videos/thumbnail', params={'id': 'vimeo:1'}, status=503
        )
        assert response.headers['Retry-After'] == '10'
        assert asked == []

    def test_a_failed_fetch_frees_its_slot(self, session, monkeypatch):
        slots = threading.BoundedSemaphore(1)
        monkeypatch.setattr(web_videos, '_thumbnail_fetches', slots)
        _video(
            session, 'vimeo', '1', OK, thumbnail_url='https://i.vimeocdn.com/video/1'
        )

        def fetch(url, **kwargs):
            raise RuntimeError('odd answer')

        monkeypatch.setattr(web_videos, 'fetch', fetch)
        with pytest.raises(RuntimeError):
            web_videos.thumbnail('vimeo:1')
        assert slots.acquire(blocking=False)


def test_parse_ids():
    assert parse_ids(
        f' youtube:{YT} ,vimeo:123/abcdef12,dailymotion:x28z33,vimeo:1/../x,'
        f'youtube:{YT},:,youtube:'
    ) == [('youtube', YT), ('vimeo', '123/abcdef12'), ('dailymotion', 'x28z33')]
