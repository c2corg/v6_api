"""The links of videos in the links tab (`video`), and what their sites say."""

from datetime import UTC, datetime

from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.video_check import GONE, OK, RESTRICTED, VideoCheck
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.tests.views.test_external_links_new import _checked, _list, _write

YT = 'aqz-KE-bpKQ'
GONE_YT = 'dQw4w9WgXcQ'
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def _video(session, provider, video_id, status, **kwargs):
    session.add(
        VideoCheck(
            provider=provider,
            video_id=video_id,
            status=status,
            last_seen_at=NOW,
            checked_at=NOW,
            **kwargs,
        )
    )
    session.flush()


def test_video_links(client, session, docs):  # noqa: F811
    # as the texts store them: canonical addresses (markdown.video)
    playing = f'https://www.youtube.com/watch?v={YT}'
    removed = f'https://www.youtube.com/watch?v={GONE_YT}&t=30'
    private = 'https://vimeo.com/123456/abcdef12'
    unknown = 'https://www.dailymotion.com/video/x1ach5z'
    other = 'http://topo.example/'
    _write(
        session,
        docs.route1,
        ' '.join(
            f'[{n}]({url})'
            for n, url in enumerate((playing, removed, private, unknown, other))
        ),
    )
    for url in (playing, removed, private, unknown, other):
        # the checker of the links sees a page for each: ok
        _checked(session, url)
    _video(session, 'youtube', YT, OK, title='Big Buck Bunny', author_name='Blender')
    _video(session, 'youtube', GONE_YT, GONE)
    _video(session, 'vimeo', '123456/abcdef12', RESTRICTED)

    body = _list(client, '?video=true')
    # the video sites only, whatever their status: removed, not playable, others
    assert [link['url'] for link in body['links']] == [
        removed,
        private,
        unknown,
        playing,
    ]
    assert body['total'] == 4
    assert body['videos_not_playable'] == 2
    videos = {link['url']: link['video'] for link in body['links']}
    assert videos[removed] == {
        'provider': 'youtube',
        'video_id': GONE_YT,
        'status': 'gone',
        'title': None,
        'author_name': None,
        'checked_at': videos[removed]['checked_at'],
    }
    assert videos[removed]['checked_at'] is not None
    assert videos[private]['status'] == 'restricted'
    assert videos[unknown]['status'] == 'unchecked'
    assert videos[unknown]['checked_at'] is None
    assert (videos[playing]['title'], videos[playing]['author_name']) == (
        'Big Buck Bunny',
        'Blender',
    )

    # the other lists: the count for the toggle, the video of each link
    every = _list(client, '?status=ok')
    assert every['videos_not_playable'] == 2
    by_url = {link['url']: link['video'] for link in every['links']}
    assert by_url[other] is None
    assert by_url[removed]['status'] == 'gone'


def test_a_video_as_written_in_a_field_is_no_video(client, session, docs):  # noqa: F811
    # an address field keeps what was written (views.markdown.field_url): not
    # the address the texts store, so no video, in the list as in its link
    locale = docs.route1.locales[0]
    links = (
        f'https://youtu.be/{GONE_YT}',
        f'https://www.youtube.com/watch?v={GONE_YT}extra',
        'https://vimeo.com/123456/abcdef12/more',
        'https://www.dailymotion.com/video/x1ach5z/more',
    )
    for url in links:
        _checked(session, url)
    for url in links:
        session.add(
            ExternalLink(
                document_id=docs.route1.document_id,
                document_locale_id=locale.id,
                lang=locale.lang,
                url=url,
                host=url.split('/')[2],
            )
        )
    session.flush()
    _video(session, 'youtube', GONE_YT, GONE)
    _video(session, 'vimeo', '123456/abcdef12', RESTRICTED)
    _video(session, 'dailymotion', 'x1ach5z', GONE)

    body = _list(client, '?video=true')
    assert body['videos_not_playable'] == 0
    assert sorted(link['url'] for link in body['links']) == sorted(links)
    assert all(link['video'] is None for link in body['links'])
