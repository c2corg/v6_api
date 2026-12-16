"""The credit of the videos (GET /videos)."""

from datetime import UTC, datetime

import pytest

from c2corg_api.models.video_check import GONE, OK, UNCHECKED, VideoCheck
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.web.videos import MAX_VIDEOS, parse_ids

VIDEOS = ('GET', '/videos')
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

    @contract(VIDEOS)
    def test_too_many(self, browser):
        ids = ','.join(f'vimeo:{n}' for n in range(MAX_VIDEOS + 1))
        response = browser.get('/videos', params={'ids': ids}, status=400)
        assert response.json['errors'][0]['name'] == 'ids'

    @contract(VIDEOS)
    def test_nothing_valid(self, browser):
        response = browser.get('/videos', params={'ids': 'evil:x'})
        assert response.json == {'videos': []}


def test_parse_ids():
    assert parse_ids(
        f' youtube:{YT} ,vimeo:123/abcdef12,dailymotion:x28z33,vimeo:1/../x,'
        f'youtube:{YT},:,youtube:'
    ) == [('youtube', YT), ('vimeo', '123/abcdef12'), ('dailymotion', 'x28z33')]
