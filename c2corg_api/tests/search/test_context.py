from types import SimpleNamespace

from c2corg_api.models.book import BOOK_TYPE
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.topo_map import MAP_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE
from c2corg_api.search.context import KIND_WORDS, get_context
from c2corg_api.search.utils import to_plain_text


def _area(*titles):
    return SimpleNamespace(locales=[SimpleNamespace(title=title) for title in titles])


def test_route_context():
    document = SimpleNamespace(
        type=ROUTE_TYPE,
        activities=['skitouring', 'snowshoeing'],
        climbing_outdoor_type=['bloc'],
        _areas=[_area('Vanoise', 'Vanoise'), _area('Savoie')],
    )
    context, kind = get_context(document)

    # all the languages of an area, once
    assert context == 'Vanoise Savoie'
    for word in ('ski', 'randonnée', 'raquettes', 'snowshoe', 'bouldering'):
        assert word in kind.split()


def test_route_types_context():
    document = SimpleNamespace(
        type=ROUTE_TYPE,
        activities=['hiking'],
        route_types=['traverse', 'raid'],
        _areas=[_area('Corse', 'Corsica')],
    )
    _, kind = get_context(document)

    for word in ('traversée', 'traversata', 'raid', 'itinérance', 'randonnée'):
        assert word in kind.split()
    # "tour" is also a summit ("Tour Ronde")
    assert 'tour' not in kind.split()


def test_waypoint_context():
    document = SimpleNamespace(
        type=WAYPOINT_TYPE,
        waypoint_type='hut',
        climbing_outdoor_types=None,
        _areas=[],
    )
    context, kind = get_context(document)

    assert context == ''
    assert {'refuge', 'cabane', 'hut', 'rifugio'} <= set(kind.split())


def test_outing_context():
    document = SimpleNamespace(
        type=OUTING_TYPE, activities=['rock_climbing'], _areas=[_area('Vercors')]
    )
    context, kind = get_context(document)

    assert context == 'Vercors'
    assert {'escalade', 'climbing', 'arrampicata', 'klettern'} <= set(kind.split())


def test_book_and_map_context():
    book = SimpleNamespace(
        type=BOOK_TYPE, author='Volodia Shahshahani', editor='Glénat', isbn=None
    )
    # what identifies them is both the context and the kind
    assert get_context(book) == ('Volodia Shahshahani Glénat',) * 2

    topo_map = SimpleNamespace(type=MAP_TYPE, code='3333 OT', editor='IGN')
    assert get_context(topo_map) == ('3333 OT IGN',) * 2


def test_other_types_have_no_context():
    assert get_context(SimpleNamespace(type='c')) == ('', '')


def test_every_activity_has_its_words():
    from c2corg_api.models.common.attributes import (
        activities,
        route_types,
        waypoint_types,
    )

    # the types without a word of their own are the ones that say nothing
    without = {'virtual', 'misc'}
    for value in [*activities, *waypoint_types, *route_types]:
        assert (value in KIND_WORDS) or value in without, value


def test_plain_text():
    plain = to_plain_text(
        'Le [b]gras[/b]', 'Voir [le site](https://a.org/x) et https://b.org/y fin'
    )
    assert 'https' not in plain
    assert 'org' not in plain
    assert 'gras' in plain
    assert 'le site' in plain
    assert 'fin' in plain
    assert to_plain_text(None, '') == ''


def test_plain_text_keeps_the_label_of_the_wiki_links():
    plain = to_plain_text('Voir [[routes/123/fr/voie-normale#topo|la voie normale]].')
    assert plain == 'Voir la voie normale.'
    assert '123' not in plain
