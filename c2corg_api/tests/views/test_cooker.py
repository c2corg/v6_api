import re

import pytest
from sqlalchemy import event

from c2corg_api.models.article import Article
from c2corg_api.models.book import Book
from c2corg_api.models.document import DocumentLocale
from c2corg_api.models.image import Image
from c2corg_api.tests import errors_of, send_json
from c2corg_api.views import markdown as views_markdown


@pytest.fixture
def image_url(client):
    """Return the URL of the images."""
    return client.registry.settings['image_url']


def test_get(client):
    markdowns = {'lang': 'fr', 'description': '**strong emphasis** and *emphasis*'}
    response = send_json(client, 'post', '/cooker', markdowns, status=200)

    htmls = response.json

    # lang is not a markdown field, it must be untouched
    assert markdowns['lang'] == htmls['lang']
    assert markdowns['description'] != htmls['description']


def _add_image(session, filename, **kwargs):
    image = Image(
        filename=filename,
        activities=['paragliding'],
        height=1500,
        image_type='collaborative',
        **kwargs,
    )
    session.add(image)
    session.flush()
    return image


def _cook(client, description):
    response = send_json(
        client,
        'post',
        '/cooker',
        {'lang': 'fr', 'description': description},
        status=200,
    )
    return response.json['description']


def test_image_known(client, session, image_url):
    image = _add_image(session, 'image.jpg')
    html = _cook(client, f'[img={image.document_id}/]')

    assert f'c2c:url="{image_url}imageMI.jpg"' in html
    assert f'c2c:url-proxy="/images/proxy/{image.document_id}?size=MI"' in html


def test_image_size(client, session):
    # the size of the original, for the UI to keep the thumbnail's space
    image = _add_image(session, 'image.jpg', width=2000)
    html = _cook(client, f'[img={image.document_id}/]')

    assert 'c2c:width="2000"' in html
    assert 'c2c:height="1500"' in html


def test_image_size_unknown(client, session):
    image = _add_image(session, 'image.jpg')
    html = _cook(client, f'[img={image.document_id}/]')

    assert 'c2c:width' not in html
    assert 'c2c:height' not in html


def test_image_size_redirected(client, session):
    # a merged image shows the image it redirects to
    image = _add_image(session, 'image.jpg', width=2000)
    merged = _add_image(session, 'merged.jpg', width=10, redirects_to=image.document_id)
    html = _cook(client, f'[img={merged.document_id}/]')

    assert 'c2c:width="2000"' in html


def test_image_unknown(client):
    html = _cook(client, '[img=999999/]')

    assert 'c2c:url=' not in html
    assert 'c2c:url-proxy="/images/proxy/999999?size=MI"' in html


def test_image_id_out_of_range(client):
    # larger than a postgres integer, must not break the query
    html = _cook(client, '[img=99999999999999999999/]')

    assert 'c2c:url=' not in html
    assert 'c2c:url-proxy=' in html


def test_image_redirected(client, session, image_url):
    # the files of a merged image are deleted, use the target ones
    image = _add_image(session, 'image.jpg')
    merged = _add_image(session, 'merged.jpg', redirects_to=image.document_id)
    html = _cook(client, f'[img={merged.document_id}/]')

    assert f'c2c:url="{image_url}imageMI.jpg"' in html
    assert f'c2c:url-proxy="/images/proxy/{merged.document_id}?size=MI"' in html


def test_not_an_image(client, session):
    article = Article(
        categories=['site_info'], activities=['hiking'], article_type='collab'
    )
    session.add(article)
    session.flush()
    html = _cook(client, f'[img={article.document_id}/]')

    assert 'c2c:url=' not in html


def test_image_sizes_and_svg(client, session, image_url):
    jpg = _add_image(session, 'image.jpg')
    svg = _add_image(session, 'image.svg')
    html = _cook(
        client,
        f'[img={jpg.document_id} big/]\n[img={jpg.document_id} '
        f'orig/]\n[img={svg.document_id} small/]\n[img={svg.document_id} orig/]',
    )

    urls = re.findall(r'c2c:url="([^"]*)"', html)
    assert [
        image_url + 'imageBI.jpg',
        image_url + 'image.jpg',
        image_url + 'imageSI.jpg',
        image_url + 'image.svg',
    ] == urls


def test_image_url_same_as_proxy(client, session):
    jpg = _add_image(session, 'image.jpg')
    svg = _add_image(session, 'image.svg')
    merged = _add_image(session, 'merged.jpg', redirects_to=jpg.document_id)
    html = _cook(
        client,
        f'[img={jpg.document_id}/]\n[img={jpg.document_id} '
        f'orig/]\n[img={svg.document_id} big/]\n'
        f'[img={svg.document_id} orig/]\n[img={merged.document_id}/]',
    )

    imgs = re.findall(r'c2c:url="([^"]*)" c2c:url-proxy="([^"]*)"', html)
    assert 5 == len(imgs)
    for url, proxy_url in imgs:
        response = client.get(proxy_url, status=302)
        assert url == response.headers['Location']


def test_images_resolved_with_one_query(client, session, db_connection):
    images = [_add_image(session, f'image{i}.jpg') for i in range(5)]
    markdowns = {
        'lang': 'fr',
        'description': '\n'.join(f'[img={i.document_id}/]' for i in images[:3]),
        'summary': '\n'.join(f'[img={i.document_id}/]' for i in images[2:]),
    }

    statements = []

    def count(conn, cursor, statement, *args):
        if 'images' in statement:
            statements.append(statement)

    event.listen(db_connection, 'before_cursor_execute', count)
    try:
        htmls = send_json(client, 'post', '/cooker', markdowns, status=200).json
    finally:
        event.remove(db_connection, 'before_cursor_execute', count)

    assert 1 == len(statements), statements
    assert 3 == htmls['description'].count('c2c:url=')
    assert 3 == htmls['summary'].count('c2c:url=')


def test_no_query_without_images(client, db_connection):
    statements = []

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(db_connection, 'before_cursor_execute', count)
    try:
        _cook(client, 'no image here')
    finally:
        event.remove(db_connection, 'before_cursor_execute', count)

    assert [] == statements


def test_get_cooked_book(client, session, image_url):
    # the image URL comes from the image_url setting
    image = _add_image(session, 'image.jpg')
    book = Book(activities=['hiking'], book_types=['biography'])
    book.locales.append(
        DocumentLocale(
            lang='en', title='Book', description=f'[img={image.document_id}/]'
        )
    )
    session.add(book)
    session.flush()

    response = client.get(f'/books/{book.document_id}?cook=en', status=200)
    html = response.json['cooked']['description']

    assert f'c2c:url="{image_url}imageMI.jpg"' in html


def test_get_cooked_document(client, session, image_url):
    image = _add_image(session, 'image.jpg')
    article = Article(
        categories=['site_info'], activities=['hiking'], article_type='collab'
    )
    article.locales.append(
        DocumentLocale(
            lang='en',
            title='Article',
            description=f'[img={image.document_id}/]\n\n[img=999999/]',
        )
    )
    session.add(article)
    session.flush()

    response = client.get(f'/articles/{article.document_id}?cook=en', status=200)
    html = response.json['cooked']['description']

    assert 1 == html.count('c2c:url=')
    assert f'c2c:url="{image_url}imageMI.jpg"' in html
    assert 'c2c:url-proxy="/images/proxy/999999?size=MI"' in html


def test_not_an_object(client):
    # a client error, not an unexpected one: the schema of the body (422)
    response = send_json(client, 'post', '/cooker', ['**bold**'], status=422)
    assert [e['loc'] for e in response.json['detail']] == [['body']]


def test_json_body_of_another_content_type(client):
    # read as JSON whatever its Content-Type, as before the schema
    response = client.post(
        '/cooker',
        '{"lang": "fr", "description": "**bold**"}',
        headers={'Content-Type': 'text/plain'},
        status=200,
    )
    assert response.json['description'] == '<p><strong>bold</strong></p>'


def test_text_too_long(client, monkeypatch):
    monkeypatch.setattr(views_markdown, 'MAX_MARKDOWN_LENGTH', 100)
    markdowns = {'lang': 'fr', 'description': 'a' * 101, 'summary': 'a'}
    res = send_json(client, 'post', '/cooker', markdowns, status=400)
    assert errors_of(res.json) == [
        {'location': 'body', 'name': 'description', 'description': 'Too long'}
    ]
