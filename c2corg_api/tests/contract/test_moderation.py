"""The answers of the moderation routes, with something to list (#2878).

The other contract tests of these routes check their errors and empty lists:
these ones fill the lists (deleted documents, broken links, duplicate
images...) so that every part of their answers is checked against the response
schemas of /openapi.json.
"""

from datetime import UTC, datetime
from unittest.mock import Mock, patch

import pytest

from c2corg_api.linkcheck import checker, fetch
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.tests.contract.documents import POINT

pytestmark = pytest.mark.usefixtures('documents')

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def image_service():
    """Fake the image service: it deletes, restores and rotates the files."""
    answer = Mock(status_code=200)
    answer.json.return_value = {'missing': ['lost.jpg'], 'filename': 'turned.jpg'}
    with patch('c2corg_api.views.image.requests.post', return_value=answer):
        yield


def _describe(documents, prefix, text):
    """Write a text in the description of a document, as a contributor."""

    def change(document):
        document['locales'][0]['description'] = text

    documents.update(prefix, change)


def _image(browser, title, image_type='collaborative', linked=None, **fields):
    """Create an image through the API, linked to some documents."""
    return browser.create(
        'images',
        {
            'filename': f'{title}.jpg',
            'activities': ['hiking'],
            'image_type': image_type,
            'geometry': {'geom': POINT},
            'locales': [{'lang': 'en', 'title': title}],
            'associations': linked or {},
            **fields,
        },
    )


def _delete(browser, document_id, user='moderator'):
    browser.request('DELETE', f'/documents/delete/{document_id}', user=user)


@contract(
    ('GET', '/documents/delete/{id}/images'),
    ('GET', '/documents/deleted'),
    ('GET', '/documents/deleted/{id}'),
    ('POST', '/documents/deleted/{id}/restore'),
    ('POST', '/documents/merged/{id}/unmerge'),
)
def test_deleted_and_merged(browser, documents):
    ids = documents.ids
    # the image of the fixture, shown and linked in the text of the waypoint
    _describe(
        documents,
        'waypoints',
        f'[img={ids["images"]}/] [[images/{ids["images"]}|a view]]',
    )
    response = browser.get(
        f'/documents/delete/{ids["images"]}/images', user='moderator'
    )
    check_snapshot('documents_delete_images', response)
    assert response.json['embedded_in'] and response.json['linked_from']

    # an outing deleted by its author, with its personal photo
    _image(browser, 'photo', 'personal', {'outings': [{'document_id': ids['outings']}]})
    response = browser.get(
        f'/documents/delete/{ids["outings"]}/images', user='contributor'
    )
    assert response.json['deleted'] == 1
    _delete(browser, ids['outings'], user='contributor')
    # a locale deleted
    documents.update(
        'xreports',
        lambda document: document['locales'].append({'lang': 'fr', 'title': 'Chute'}),
    )
    _delete(browser, f'{ids["xreports"]}/fr')
    # an article merged into another
    source = browser.create(
        'articles',
        {
            'categories': ['site_info'],
            'activities': ['hiking'],
            'article_type': 'collab',
            'locales': [{'lang': 'en', 'title': 'Duplicate'}],
        },
    )
    browser.post(
        '/documents/merge',
        {'source_document_id': source, 'target_document_id': ids['articles']},
        user='moderator',
    )

    response = browser.get('/documents/deleted', user='moderator')
    check_snapshot('documents_deleted_entries', response)
    entries = response.json['documents']
    assert {(e['kind'], e['lang']) for e in entries} == {
        ('deleted', None),
        ('deleted', 'fr'),
        ('merged', None),
    }
    outing = next(e['id'] for e in entries if e['document_id'] == ids['outings'])
    merge = next(e['id'] for e in entries if e['kind'] == 'merged')

    response = browser.get(f'/documents/deleted/{outing}', user='moderator')
    check_snapshot('documents_deleted_one', response)
    assert response.json['deleted_images'] and response.json['associations']
    check_snapshot(
        'documents_deleted_restore',
        browser.post(f'/documents/deleted/{outing}/restore', {}, user='moderator'),
    )
    check_snapshot(
        'documents_merged_unmerge',
        browser.post(f'/documents/merged/{merge}/unmerge', {}, user='moderator'),
    )


@contract(
    ('GET', '/images/orphans'),
    ('GET', '/images/duplicates'),
    ('POST', '/images/duplicates/dismiss'),
    ('POST', '/images/rotate'),
)
def test_images(browser, documents):
    ids = documents.ids
    waypoint = {'waypoints': [{'document_id': ids['waypoints']}]}
    # the same photo uploaded twice
    copy = {
        'file_size': 1234567,
        'width': 4000,
        'height': 3000,
        'date_time': '2026-07-14T10:00:00+00:00',
        'camera_name': 'Camera',
    }
    first = _image(browser, 'first', linked=waypoint, **copy)
    # the second one linked to no document any more, but shown in a text: its
    # link to the waypoint removed, then the book it was also linked to deleted
    second = _image(
        browser,
        'second',
        linked={**waypoint, 'books': [{'document_id': ids['books']}]},
        **copy,
    )
    browser.request(
        'DELETE',
        '/associations',
        {'parent_document_id': ids['waypoints'], 'child_document_id': second},
        user='moderator',
    )
    _delete(browser, ids['books'])
    _describe(documents, 'routes', f'[img={second}/]\n\n[[images/{second}|copy]]')

    response = browser.get('/images/orphans', user='moderator')
    check_snapshot('images_orphans_one', response)
    orphan = next(i for i in response.json['images'] if i['document_id'] == second)
    assert orphan['last_unlink'] and orphan['embedded_in'] and orphan['linked_from']

    response = browser.get('/images/duplicates', user='moderator')
    check_snapshot('images_duplicates_one', response)
    assert response.json['sets']
    check_snapshot(
        'images_duplicates_dismiss',
        browser.post(
            '/images/duplicates/dismiss',
            {'image_ids': [first, second]},
            user='moderator',
        ),
    )
    check_snapshot(
        'images_rotate',
        browser.post('/images/rotate', {'document_id': first}, user='moderator'),
    )


@contract(('GET', '/documents/broken-links'), ('GET', '/images/broken-embeds'))
def test_broken_links_and_embeds(browser, documents):
    ids = documents.ids
    image = _image(browser, 'deleted')
    _describe(
        documents,
        'routes',
        f'[[routes/9999999|missing]] [[waypoints/{ids["articles"]}|wrong type]] '
        f'[[books/{ids["books"]}|deleted]]\n\n[img=9999999/]\n\n'
        f'[img={ids["waypoints"]}/]\n\n[img={image}/]',
    )
    _delete(browser, ids['books'])
    _delete(browser, image)

    response = browser.get('/documents/broken-links', user='moderator')
    check_snapshot('documents_broken_links_some', response)
    assert {link['reason'] for link in response.json['links']} == {
        'missing',
        'wrong_type',
        'deleted',
    }
    response = browser.get('/images/broken-embeds', user='moderator')
    check_snapshot('images_broken_embeds_some', response)
    assert {embed['reason'] for embed in response.json['embeds']} == {
        'missing',
        'not_image',
        'deleted',
    }


@contract(
    ('GET', '/documents/site-addresses'),
    ('POST', '/documents/site-addresses/rewrite'),
    ('GET', '/documents/link/{id}'),
)
def test_site_addresses(browser, documents):
    ids = documents.ids
    _describe(
        documents,
        'routes',
        f'See https://www.camptocamp.org/waypoints/{ids["waypoints"]}/en/mont-pourri '
        'and https://www.camptocamp.org/routes/9999999 .',
    )
    response = browser.get('/documents/site-addresses', user='moderator')
    check_snapshot('documents_site_addresses_one', response)
    (document,) = response.json['documents']
    assert document['rewrites'] and document['manual']
    # the title of a route has the title of its main waypoint as prefix
    response = browser.get(f'/documents/link/{ids["routes"]}', params={'lang': 'en'})
    check_snapshot('documents_link', response)
    assert response.json['title_prefix'] == 'Mont Pourri'
    check_snapshot(
        'documents_site_addresses_rewrite',
        browser.post(
            '/documents/site-addresses/rewrite',
            {'document_id': ids['routes']},
            user='moderator',
        ),
    )


DEAD = 'http://dead.example/a'
OLD = 'http://moved.example/old'
NEW = 'https://moved.example/new'


@pytest.fixture
def checked_links(session, documents, user_ids, monkeypatch):
    """A route linking a dead page, and a page that moved, as checked."""
    _describe(documents, 'routes', f'[dead]({DEAD}) [moved]({OLD}) and <{OLD}>')
    session.add(LinkHost(host='dead.example'))
    session.add(LinkHost(host='moved.example', robots_fetched_at=NOW))
    session.add(
        LinkCheck(
            url=DEAD,
            host='dead.example',
            status='dead',
            error='dns',
            failures=3,
            first_failure_at=NOW,
            last_seen_at=NOW,
            last_checked_at=NOW,
            # a copy in the Wayback Machine, refused
            archive_url=f'https://web.archive.org/web/20200101000000/{DEAD}',
            archive_captured_at=NOW,
            archive_title='Topo',
            archive_doubts='soft_404',
            archive_looked_up_at=NOW,
            archive_review='refused',
            archive_reviewed_by=user_ids['moderator'],
            archive_reviewed_at=NOW,
        )
    )
    session.add(
        LinkCheck(
            url=OLD,
            host='moved.example',
            status='moved',
            http_status=301,
            final_url=NEW,
            first_title='Topo',
            failures=0,
            last_seen_at=NOW,
            last_checked_at=NOW,
            last_ok_at=NOW,
        )
    )
    session.flush()
    answer = fetch.Answer(
        url=OLD,
        urls=[OLD, NEW],
        statuses=[301, 200],
        http_status=200,
        content_type='text/html',
        title='Topo',
    )
    monkeypatch.setattr(
        checker, 'fetch', lambda url, read_body=True, timeout=None: answer
    )


@pytest.mark.usefixtures('checked_links')
@contract(
    ('GET', '/documents/external-links'),
    ('GET', '/documents/external-links/{id}'),
    ('POST', '/documents/external-links/review'),
    ('POST', '/documents/external-links/review-host'),
    ('POST', '/documents/external-links/recheck'),
    ('POST', '/documents/external-links/replace'),
)
def test_external_links(browser, documents):
    response = browser.get(
        '/documents/external-links', params={'status': 'dead,moved'}, user='moderator'
    )
    check_snapshot('documents_external_links_some', response)
    assert {link['url'] for link in response.json['links']} == {DEAD, OLD}
    response = browser.get(
        f'/documents/external-links/{documents.ids["routes"]}', user='moderator'
    )
    check_snapshot('documents_external_links_marked', response)
    assert {link['mark'] for link in response.json['links']} == {'broken', 'moved'}

    # a review, then none (null)
    for review in ('gone', None):
        response = browser.post(
            '/documents/external-links/review',
            {'url': DEAD, 'review': review},
            user='moderator',
        )
        check_snapshot(f'documents_external_links_review_{review or "none"}', response)
    for review in ('trusted', None):
        response = browser.post(
            '/documents/external-links/review-host',
            {'host': 'dead.example', 'review': review},
            user='moderator',
        )
        name = f'documents_external_links_review_host_{review or "none"}'
        check_snapshot(name, response)
    check_snapshot(
        'documents_external_links_recheck',
        browser.post(
            '/documents/external-links/recheck', {'url': DEAD}, user='moderator'
        ),
    )
    response = browser.post(
        '/documents/external-links/replace',
        {'url': OLD, 'new_url': NEW},
        user='moderator',
    )
    check_snapshot('documents_external_links_replace', response)
    assert response.json['documents'] == [documents.ids['routes']]
