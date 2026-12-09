"""The match of a partner route to the c2c routes of the same summits (pure)."""

from fractions import Fraction

import pytest

from c2corg_api.partners import route_matching
from c2corg_api.partners.route_matching import (
    AMBIGUITY,
    MIN_SIMILARITY,
    pick_route,
    scores,
    similarity,
)

SKI = ['skitouring']


def locale(document_id, title, prefix='Pic', activities=('skitouring',)):
    """A row of a c2c route locale, as the query gives it."""
    return {
        'document_id': document_id,
        'activities': list(activities),
        'title': title,
        'title_prefix': prefix,
    }


def plain(document_id, title):
    """A row without prefix: the words of the title only."""
    return locale(document_id, title, prefix=None)


ROWS = [
    locale(1, 'Par le tunnel'),
    locale(2, 'Par le tunnel est'),
    locale(3, 'Face nord'),
]


def test_the_thresholds_are_those_of_the_first_design():
    assert MIN_SIMILARITY == Fraction(1, 2)
    assert AMBIGUITY == Fraction(1, 10)
    assert route_matching.METHOD == 'name'


def test_similarity_of_the_folded_words():
    assert (
        similarity(
            'Roc Rouge, De St François Longchamp', 'Roc Rouge De St Francois Longchamp'
        )
        == 1
    )
    assert similarity('', 'x') == 0
    assert similarity(None, 'x') == 0
    assert similarity('Face nord', 'Face sud') == pytest.approx(1 / 3)
    assert similarity('Face nord', 'Couloir ouest') == 0


def test_pick_the_route_of_the_title_with_or_without_its_summit():
    # the summit is the prefix of the c2c route, and the start of the partner's title
    assert pick_route('Pic, Face nord', SKI, ROWS) == (3, 1.0)
    assert pick_route('Face nord', SKI, ROWS) == (3, 1.0)
    # case, accents, text in brackets and elevation do not count
    assert pick_route('FACE NORD (2440 m)', SKI, ROWS) == (3, 1.0)
    # the summit is spelled as a part of its prefix: the route words are the same
    rows = [locale(1, 'Combe NE', prefix="Pic de l'Etendard")]
    assert pick_route('Etendard, Combe NE', SKI, rows) == (1, 1.0)
    assert pick_route("Pic de l'Etendard, Combe NE", SKI, rows) == (1, 1.0)


def test_no_match_without_a_common_activity():
    assert pick_route('Pic, Face nord', ['hiking'], ROWS) is None
    assert pick_route('Pic, Face nord', [], ROWS) is None
    assert (
        pick_route(
            'Pic, Face nord', SKI, [locale(3, 'Face nord', activities=('hiking',))]
        )
        is None
    )
    # a route of another activity does not compete either
    mixed = [*ROWS, locale(9, 'Pic Face nord', activities=('hiking',))]
    assert pick_route('Pic, Face nord', SKI, mixed) == (3, 1.0)
    assert 9 not in [i for i, _ in scores('Pic, Face nord', SKI, mixed)]
    # one activity in common among several is enough
    both = [locale(3, 'Face nord', activities=('hiking', 'skitouring'))]
    assert pick_route('Pic, Face nord', ['snowshoeing', 'skitouring'], both)[0] == 3


def test_no_match_when_too_different():
    assert pick_route('Pic, Autre', SKI, ROWS) is None
    # 1 word of 3 in common
    assert pick_route('Face sud', SKI, ROWS) is None


def test_the_least_score_is_included():
    rows = [plain(1, 'a b c'), plain(2, 'x')]
    # 2 words of 4: 0.5
    assert pick_route('a b d', SKI, rows) == (1, 0.5)
    # 2 words of 6
    assert pick_route('a b d e f', SKI, rows) is None


def test_no_match_when_two_routes_are_as_like():
    # two routes of the same title (twins)
    twin = [*ROWS[:1], locale(5, 'Par le tunnel')]
    assert pick_route('Pic, Par le tunnel', SKI, twin) is None
    # 1.0 and 10/11: closer than 0.1
    rows = [plain(1, 'a b c d e f g h i j'), plain(2, 'a b c d e f g h i j k')]
    assert pick_route('a b c d e f g h i j', SKI, rows) is None
    # 1.0 and 0.8 are not
    assert pick_route('Pic, Par le tunnel', SKI, ROWS[:2]) == (1, 1.0)


def test_the_margin_is_exact_not_a_float():
    # 1 and 0.9 are 0.1 apart, as are 0.6 and 0.5: not within the margin. With
    # floats, 1 - 0.9 and 0.6 - 0.5 are 0.0999...
    rows = [plain(1, 'a b c d e f g h i j'), plain(2, 'a b c d e f g h i')]
    assert scores('a b c d e f g h i j', SKI, rows) == [
        (1, Fraction(1)),
        (2, Fraction(9, 10)),
    ]
    assert pick_route('a b c d e f g h i j', SKI, rows) == (1, 1.0)
    rows = [plain(1, 'a b c'), plain(2, 'a b c f')]
    assert [s for _, s in scores('a b c d e', SKI, rows)] == [
        Fraction(3, 5),
        Fraction(1, 2),
    ]
    assert pick_route('a b c d e', SKI, rows) == (1, 0.6)


def test_a_route_under_the_least_score_still_blocks_a_close_match():
    # 3 of 6: the least score, alone it is a match
    best = plain(1, 'a b c')
    assert pick_route('a b c d e f', SKI, [best]) == (1, 0.5)
    # the other has 5 of 11, a little less: unsure
    close = plain(2, 'a b c d e v w x y z')
    assert pick_route('a b c d e f', SKI, [best, close]) is None


def test_the_best_locale_of_a_route_counts():
    rows = [
        locale(1, 'Face nord'),
        locale(1, 'Nordwand'),
        locale(2, 'Couloir'),
    ]
    assert pick_route('Nordwand', SKI, rows) == (1, 1.0)
    assert pick_route('Face nord', SKI, rows) == (1, 1.0)
    # a route with two locales does not compete with itself
    assert len(scores('Face nord', SKI, rows)) == 2


def test_the_summit_is_not_the_route():
    # the same summit makes two routes alike when it is left in the comparison:
    # "Pic Test, Z" and "Pic Test Autre" share 2 words of 4
    rows = [locale(1, 'Autre', prefix='Pic Test')]
    assert pick_route('Pic Test, Z', SKI, rows) is None
    assert pick_route('Pic Test, Z', SKI, rows, summits=['Pic Test']) is None
    assert pick_route('Itinerario', SKI, rows, summits=['Pic Test']) is None
    assert pick_route('Combe Z', SKI, [locale(1, 'Combe Y', prefix='Pic Test')]) is None
    # a title that is only the summit says nothing of the route
    assert pick_route('Pic Test', SKI, rows) is None
    assert pick_route('Pic Test', SKI, rows, summits=['Pic Test']) is None
    assert (
        pick_route('Pic Test', SKI, [locale(1, 'Pic Test', prefix='Pic Test')]) is None
    )
    # the routes are told apart by their own words, with the summit or without
    rows = [locale(1, 'Combe NE', prefix='Pic Test'), locale(2, 'Combe SO', 'Pic Test')]
    assert pick_route('Pic Test, Combe NE', SKI, rows) == (1, 1.0)
    assert pick_route('Combe SO', SKI, rows) == (2, 1.0)


def test_the_names_of_the_summits_of_the_partner_route_are_left_out_too():
    # the c2c routes have no prefix: the summit is in their title
    rows = [plain(1, 'Pic Test voie normale'), plain(2, 'Voie du nord')]
    # alone: 1 word of 4
    assert pick_route('Normale', SKI, rows) is None
    # without the summit: 1 word of 2
    assert pick_route('Normale', SKI, rows, summits=['Pic Test']) == (1, 0.5)
    assert pick_route('Pic Test normale', SKI, rows, summits=['Pic Test']) == (1, 0.5)
    # every name of the summit counts (languages), a missing one does no harm
    summits = ['Autre sommet', None, '', 'Pic Test']
    assert pick_route('Normale', SKI, rows, summits=summits) == (1, 0.5)
    assert pick_route('Normale', SKI, rows, summits=[None, '']) is None
    # another summit does not help
    assert pick_route('Normale', SKI, rows, summits=['Autre sommet']) is None


def test_nothing_to_match():
    assert pick_route(None, SKI, ROWS) is None
    assert pick_route('', SKI, ROWS) is None
    assert pick_route('Face nord', SKI, []) is None
    assert scores('Face nord', SKI, []) == []
    # a title that folds to nothing
    assert pick_route('(2440 m)', SKI, ROWS) is None
    # rows without a title, a prefix or activities
    assert pick_route('Face nord', SKI, [{'document_id': 1, 'activities': SKI}]) is None
    assert (
        pick_route('Face nord', SKI, [{'document_id': 1, 'title': 'Face nord'}]) is None
    )


def test_the_order_of_equal_scores_is_that_of_the_ids():
    rows = [locale(7, 'Face nord'), locale(3, 'Face nord')]
    assert [i for i, _ in scores('Face nord', SKI, rows)] == [3, 7]
