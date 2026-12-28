"""The preview of the documents (`GET /{type}/{id}/{lang}/preview`)."""

import datetime
import time

import pytest

from c2corg_api.models.article import Article
from c2corg_api.models.association import Association
from c2corg_api.models.book import Book
from c2corg_api.models.cache_version import update_cache_version
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.image import Image
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.views.document import create_new_version

GEOM = 'SRID=3857;POINT(635956 5723604)'


@pytest.fixture
def add(session, user_ids):
    """Save a new document, with its first version."""

    def add_document(document):
        session.add(document)
        session.flush()
        create_new_version(document, user_ids['contributor'])
        session.flush()
        return document

    return add_document


@pytest.fixture
def book(add):
    return add(
        Book(
            activities=['hiking'],
            book_types=['topo'],
            author='Gaston Rébuffat',
            locales=[
                DocumentLocale(lang='en', title='100 routes', summary='A classic'),
                DocumentLocale(lang='fr', title='100 courses'),
            ],
        )
    )


@pytest.fixture
def add_image(session, add):
    def add_image_to(document, name, quality='medium', year=2020, **fields):
        image = add(
            Image(
                filename=f'{name}.jpg',
                image_type='collaborative',
                quality=quality,
                date_time=datetime.datetime(year, 1, 1, tzinfo=datetime.UTC),
                **fields,
            )
        )
        session.add(Association.create(document, image))
        session.flush()
        update_cache_version(document)
        return image

    return add_image_to


def _preview(client, path, status=200, **kwargs):
    return client.get(f'{path}/preview', status=status, **kwargs)


def _summary(client, document, lang='en'):
    path = f'/books/{document.document_id}/{lang}'
    return _preview(client, path).json['locales'][0]['summary']


def _set(session, document, **texts):
    locale = document.get_locale('en')
    for field, text in texts.items():
        setattr(locale, field, text)
    session.flush()
    update_cache_version(document)


def test_book(client, book):
    body = _preview(client, f'/books/{book.document_id}/en').json
    assert body['document_id'] == book.document_id
    assert body['type'] == 'b'
    assert body['activities'] == ['hiking']
    assert body['book_types'] == ['topo']
    assert body['author'] == 'Gaston Rébuffat'
    assert body['image'] is None
    assert 'associations' not in body
    (locale,) = body['locales']
    assert (locale['lang'], locale['title']) == ('en', '100 routes')
    assert locale['summary'] == 'A classic'
    # not the whole text
    assert 'description' not in locale


def test_article(client, add):
    article = add(
        Article(
            categories=['technical'],
            activities=['hiking'],
            article_type='collab',
            locales=[DocumentLocale(lang='en', title='Roping up')],
        )
    )
    body = _preview(client, f'/articles/{article.document_id}/en').json
    assert body['categories'] == ['technical']
    assert body['locales'][0]['summary'] is None


def test_waypoint(client, add):
    hut = add(
        Waypoint(
            waypoint_type='hut',
            elevation=3375,
            custodianship='accessible_when_wardened',
            geometry=DocumentGeometry(geom=GEOM),
            locales=[WaypointLocale(lang='en', title='Torino')],
        )
    )
    body = _preview(client, f'/waypoints/{hut.document_id}/en').json
    assert body['waypoint_type'] == 'hut'
    assert body['elevation'] == 3375
    assert 'hut_category' in body


def test_route_and_outing(client, add):
    route = add(
        Route(
            activities=['snow_ice_mixed'],
            global_rating='AD',
            elevation_max=4001,
            height_diff_up=700,
            geometry=DocumentGeometry(geom=GEOM),
            locales=[RouteLocale(lang='en', title='Ridge', title_prefix='Rochefort')],
        )
    )
    body = _preview(client, f'/routes/{route.document_id}/en').json
    assert body['global_rating'] == 'AD'
    assert body['elevation_max'] == 4001
    assert body['height_diff_up'] == 700
    assert body['areas'] == []
    assert body['locales'][0]['title_prefix'] == 'Rochefort'

    outing = add(
        Outing(
            activities=['snow_ice_mixed'],
            date_start=datetime.date(2026, 7, 12),
            date_end=datetime.date(2026, 7, 12),
            locales=[OutingLocale(lang='en', title='Ridge')],
        )
    )
    body = _preview(client, f'/outings/{outing.document_id}/en').json
    assert body['date_end'] == '2026-07-12'
    assert body['author']['name'] == 'Contributor'


@pytest.mark.parametrize(('lang', 'expected'), [('fr', 'fr'), ('it', 'fr')])
def test_lang(client, book, lang, expected):
    # else the best other language (it: fr before en)
    body = _preview(client, f'/books/{book.document_id}/{lang}').json
    assert [locale['lang'] for locale in body['locales']] == [expected]


@pytest.mark.parametrize(
    ('summary', 'expected'),
    [
        ('See [[routes/12/fr/slug|the route]] first', 'See the route first'),
        ('See [the site](https://example.org/a) first', 'See the site first'),
        ('[img=12 right]the legend[/img]\nA text', 'A text'),
        ('[img=12 right/] A text', 'A text'),
        ('[img=12]See [[waypoints/2|the hut]][/img] A text', 'A text'),
        ('[img=12] A text [img=13]b[/img]', 'A text'),
        ('[img=12/] A text [img=13]the legend[/img]', 'A text'),
        ('!!! Closed in winter! Ask first', 'Closed in winter! Ask first'),
        ('word ' * 100, 'word ' * 59 + 'word…'),
        # a link at the limit is not cut in its address
        (
            'x' * 290 + ' [[routes/12/fr/a-long-slug|the route]]',
            'x' * 290 + ' the route',
        ),
    ],
)
def test_summary(client, session, book, summary, expected):
    _set(session, book, summary=summary)
    assert _summary(client, book) == expected


@pytest.mark.parametrize('empty', [None, '', '  \n', '[img=12/]'])
def test_description_without_summary(client, session, book, empty):
    description = '## Approach\nL# | 5c | 30 m\n| a | b |\nFrom the hut, **go up**.'
    _set(session, book, summary=empty, description=description)
    assert _summary(client, book) == 'From the hut, **go up**.'


@pytest.mark.parametrize('repeated', ['\n', '[img=', '[img=1]', '[[', '!'])
def test_long_text(client, session, book, repeated):
    # in a time that grows with the length: seconds or minutes otherwise
    start = time.perf_counter()
    _set(session, book, summary=None, description=repeated * 50_000)
    _summary(client, book)
    assert time.perf_counter() - start < 2


# almost all that is read, and not shown
_ADDRESS = 'Go https://a.org/' + 'a' * 4960 + ' '


@pytest.mark.parametrize(
    ('description', 'expected'),
    [
        # after a long start that is not text
        ('L# | 5c | 30 m\n' * 400 + 'Nice route.', 'Nice route.'),
        ('[img=12]' + 'a' * 5100 + '[/img] Nice route.', 'Nice route.'),
        # a link cut where the reading stops
        (_ADDRESS + '[[routes/12/fr/a-long-slug|the route]]', 'Go'),
        (_ADDRESS + '[the route](/routes/12/fr/a-long-slug)', 'Go'),
        (_ADDRESS + 'www.abc [[routes/12|a]] then', 'Go'),
        # brackets that are not a link
        ('In [0, 1). ' + _ADDRESS.strip() + 'a' * 100, 'In [0, 1). Go'),
        ('In [[0, 1). ' + _ADDRESS.strip() + 'a' * 100, 'In [[0, 1). Go'),
    ],
)
def test_long_description(client, session, book, description, expected):
    _set(session, book, summary=None, description=description)
    assert _summary(client, book) == expected
    # the same for a summary, whose lines are all text
    if not description.startswith('L#'):
        _set(session, book, summary=description, description=None)
        assert _summary(client, book) == expected


def test_no_text(client, session, book):
    _set(session, book, summary=None, description=None)
    assert _summary(client, book) is None


def test_image(client, book, add_image):
    # the best quality, then the most recent
    add_image(book, 'draft', quality='draft', year=2025)
    add_image(book, 'older', quality='great', year=2010)
    best = add_image(book, 'best', quality='great', year=2015, width=1600, height=1067)
    add_image(book, 'fine', quality='fine', year=2024)
    body = _preview(client, f'/books/{book.document_id}/en').json
    assert body['image'] == {
        'document_id': best.document_id,
        'filename': 'best.jpg',
        'width': 1600,
        'height': 1067,
    }


def test_image_document(client, book, add_image):
    # its texts from the start: its first version gives its creator
    texts = DocumentLocale(lang='en', title='The summit', description='At dawn')
    image = add_image(
        book, 'summit', width=1600, height=1067, author='Ann', locales=[texts]
    )
    body = _preview(client, f'/images/{image.document_id}/en').json
    assert body['type'] == 'i'
    # itself
    assert body['image'] == {
        'document_id': image.document_id,
        'filename': 'summit.jpg',
        'width': 1600,
        'height': 1067,
    }
    assert body['author'] == 'Ann'
    assert body['creator']['name'] == 'Contributor'
    (locale,) = body['locales']
    assert (locale['title'], locale['summary']) == ('The summit', 'At dawn')


def test_image_document_without_text(client, book, add_image):
    image = add_image(book, 'untitled')
    body = _preview(client, f'/images/{image.document_id}/en').json
    assert body['locales'] == []
    assert body['image']['width'] is None


def test_image_without_date(client, session, book, add_image):
    add_image(book, 'undated').date_time = None
    dated = add_image(book, 'dated')
    session.flush()
    body = _preview(client, f'/books/{book.document_id}/en').json
    assert body['image']['document_id'] == dated.document_id


def test_updated_image(client, session, book, add_image):
    # the preview is cached: a change of the images changes its key
    first = add_image(book, 'first', quality='great')
    second = add_image(book, 'second', quality='fine')
    path = f'/books/{book.document_id}/en'
    assert _preview(client, path).json['image']['document_id'] == first.document_id

    first.quality = 'draft'
    session.flush()
    update_cache_version(first)
    assert _preview(client, path).json['image']['document_id'] == second.document_id


def test_etag(client, book):
    path = f'/books/{book.document_id}/en'
    etag = _preview(client, path).headers['ETag']
    _preview(client, path, status=304, headers={'If-None-Match': etag})


def test_listing_not_changed(client, session, book):
    # the listings keep the whole summary (same cached document)
    summary = 'word ' * 100
    _set(session, book, summary=summary)
    _summary(client, book)
    (listed,) = client.get('/books?pl=en', status=200).json['documents']
    assert listed['locales'][0]['summary'] == summary
    assert 'image' not in listed


def test_redirected(client, session, add, book):
    merged = add(
        Book(
            activities=['hiking'],
            book_types=['topo'],
            locales=[DocumentLocale(lang='en', title='Duplicate')],
        )
    )
    merged.redirects_to = book.document_id
    session.flush()
    body = _preview(client, f'/books/{merged.document_id}/en').json
    assert body['redirects_to'] == book.document_id
    assert sorted(body['available_langs']) == ['en', 'fr']


def test_not_found(client, book):
    _preview(client, '/books/9999999/en', status=404)
    # a document of another type
    _preview(client, f'/routes/{book.document_id}/en', status=404)
    _preview(client, f'/books/{book.document_id}/xx', status=422)


@pytest.mark.parametrize('prefix', ['areas', 'maps', 'profiles', 'xreports'])
def test_types_without_preview(client, prefix):
    _preview(client, f'/{prefix}/1/en', status=404)
