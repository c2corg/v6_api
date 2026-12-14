"""The match of a partner route to the c2c routes of the same summits (pure)."""

from fractions import Fraction

from c2corg_api.partners.route_matching import pick_route, scores, title_summit, words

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


def test_pick_the_route_of_the_title_with_or_without_its_summit():
    # the summit is the prefix of the c2c route, and the start of the partner's title
    assert pick_route('Pic, Face nord', SKI, ROWS) == (3, 1.0)
    assert pick_route('Face nord', SKI, ROWS) == (3, 1.0)
    # case, accents, text in brackets and elevation do not count
    assert pick_route('FACE NORD (2440 m)', SKI, ROWS) == (3, 1.0)
    assert pick_route('Pic, Façe-Nord', SKI, ROWS) == (3, 1.0)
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
    rows = [plain(1, 'aa bb cc'), plain(2, 'x')]
    # 2 words of 4: 0.5
    assert pick_route('aa bb dd', SKI, rows) == (1, 0.5)
    # 2 words of 6
    assert pick_route('aa bb dd ee ff', SKI, rows) is None


def test_no_match_when_two_routes_are_as_like():
    # two routes of the same title (twins)
    twin = [*ROWS[:1], locale(5, 'Par le tunnel')]
    assert pick_route('Pic, Par le tunnel', SKI, twin) is None
    # 1.0 and 10/11: closer than 0.1
    rows = [
        plain(1, 'aa bb cc dd ee ff gg hh ii jj'),
        plain(2, 'aa bb cc dd ee ff gg hh ii jj kk'),
    ]
    assert pick_route('aa bb cc dd ee ff gg hh ii jj', SKI, rows) is None
    # 1.0 and 0.8 are not
    assert pick_route('Pic, Par le tunnel', SKI, ROWS[:2]) == (1, 1.0)


def test_the_margin_is_exact_not_a_float():
    # 1 and 0.9 are 0.1 apart, as are 0.6 and 0.5: not within the margin. With
    # floats, 1 - 0.9 and 0.6 - 0.5 are 0.0999...
    rows = [
        plain(1, 'aa bb cc dd ee ff gg hh ii jj'),
        plain(2, 'aa bb cc dd ee ff gg hh ii'),
    ]
    assert scores('aa bb cc dd ee ff gg hh ii jj', SKI, rows) == [
        (1, Fraction(1)),
        (2, Fraction(9, 10)),
    ]
    assert pick_route('aa bb cc dd ee ff gg hh ii jj', SKI, rows) == (1, 1.0)
    rows = [plain(1, 'aa bb cc'), plain(2, 'aa bb cc ff')]
    assert [s for _, s in scores('aa bb cc dd ee', SKI, rows)] == [
        Fraction(3, 5),
        Fraction(1, 2),
    ]
    assert pick_route('aa bb cc dd ee', SKI, rows) == (1, 0.6)


def test_a_route_under_the_least_score_still_blocks_a_close_match():
    # 3 of 6: the least score, alone it is a match
    best = plain(1, 'aa bb cc')
    assert pick_route('aa bb cc dd ee ff', SKI, [best]) == (1, 0.5)
    # the other has 5 of 11, a little less: unsure
    close = plain(2, 'aa bb cc dd ee vv ww xx yy zz')
    assert pick_route('aa bb cc dd ee ff', SKI, [best, close]) is None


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
    assert pick_route('Combe Z', SKI, [locale(1, 'Combe Q', prefix='Pic Test')]) is None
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
    rows = [plain(1, 'Pic Test couloir normale'), plain(2, 'Voie du nord')]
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


# real titles (partner / c2c) that the words of the title put apart


def test_the_compass_is_one_word_whatever_its_spelling():
    rows = [locale(1, 'Versant NW', prefix='Pic des Cabottes')]
    assert pick_route('Pic des Cabottes, Versant Nord-Ouest', SKI, rows) == (1, 1.0)
    assert pick_route('Pic des Cabottes, versant nord ovest', SKI, rows) == (1, 1.0)
    rows = [locale(1, 'Versant SW', prefix='Le Cheval Noir')]
    assert pick_route('Le Cheval Noir, versant Sud-Ouest', SKI, rows) == (1, 1.0)
    rows = [locale(1, 'Couloir W', prefix='Aiguille des Saints Pères')]
    assert pick_route('Aiguille des Saints Pères, Couloir Ouest', SKI, rows) == (1, 1.0)
    rows = [locale(1, 'Versant NE', prefix='Tête de Clotinaille')]
    assert pick_route('Tête de Clotinaille, versant Nord Est', SKI, rows) == (1, 1.0)


def test_grand_arc_south_slope():
    """c2c#2905."""
    rows = [
        locale(1, 'Versant S', prefix='Grand Arc'),
        locale(2, 'Versant E', prefix='Grand Arc'),
        locale(3, 'Versant S', prefix='Petit Arc'),
    ]
    assert pick_route('Le Grand Arc, Versant Sud', SKI, rows) == (1, 1.0)


def test_south_and_south_east_stay_apart():
    rows = [plain(1, 'Versant S'), plain(2, 'Versant SE')]
    assert pick_route('Versant SE', SKI, rows) == (2, 1.0)
    assert pick_route('Versant Sud-Est', SKI, rows) == (2, 1.0)
    assert pick_route('Versant Sud', SKI, rows) == (1, 1.0)
    # two routes with the same words, however they are spelled: no pick
    rows = [plain(1, 'Versant Sud'), plain(2, 'Versant S')]
    assert pick_route('Versant S', SKI, rows) is None


def test_e_and_o_are_the_compass_after_a_route_word_only():
    rows = [plain(1, 'Couloir E'), plain(2, 'Couloir W')]
    assert pick_route('Couloir e', SKI, rows) == (1, 1.0)
    assert pick_route('Canale o', SKI, [plain(3, 'Canale W')]) == (3, 1.0)
    # "and": a stop word
    assert words('Pointe e Couloir') == words('Pointe Couloir')
    assert words('Cima o Punta') == words('Cima Punta')


def test_titles_with_no_word_of_their_own_are_left_alone():
    rows = [plain(1, 'A1'), plain(2, 'B')]
    assert pick_route('A1', SKI, rows) == (1, 1.0)
    assert pick_route('B', SKI, rows) == (2, 1.0)
    assert pick_route('A', SKI, rows) is None


def test_stop_words_and_the_normal_route_do_not_dilute_the_score():
    rows = [locale(1, 'Combe Madame (voie normale)', prefix='Rocher Blanc')]
    assert pick_route('Rocher Blanc, Par la Combe Madame', SKI, rows) == (1, 1.0)
    rows = [locale(1, 'Par Engstligenalp', prefix='Tierhörnli')]
    assert pick_route('Tierhörnli: Von Engstligenalp', SKI, rows) == (1, 1.0)
    assert words('Normalweg') == words('Klassischer Weg') == words('via normale')
    assert words('da Pila') == words('Depuis Pila') == words('Pila')


def test_bracketed_text_is_a_name_too():
    rows = [locale(1, 'Face N (voie Bibollet)', prefix="L'Etale")]
    assert pick_route("L'Etale, Voie Bibollet (Facette Nord des arêtes)", SKI, rows)
    # but not an elevation, nor a place that the other title does not give
    rows = [locale(1, 'Da Riale (Val Formazza)', prefix="Punta d'Elgio")]
    assert pick_route('Elgio (Punta d’) o Helgenhorn da Riale', SKI, rows) == (1, 0.5)


def test_a_route_of_another_summit_neither_matches_nor_blocks():
    """Real pairs: the Col de la Croix is not the Rocher Blanc."""
    rocher = locale(45940, 'Combe Madame (voie normale)', prefix='Rocher Blanc')
    assert pick_route('Col de la Croix, par la Combe Madame', SKI, [rocher]) is None
    assert pick_route('Rocher Blanc, Par la Combe Madame', SKI, [rocher]) == (
        45940,
        1.0,
    )
    # the Mont Gelé and the Colle di Crête Sèche are not the Trouma des Boucs
    trouma = locale(324476, 'De Ruz, par Crête Sèche', prefix='Trouma des Boucs')
    assert (
        pick_route('Gelé (Mont) da Ruz per il Rifugio Crête Sèche', SKI, [trouma])
        is None
    )
    assert pick_route('Crête Sèche (Colle di) da Ruz', SKI, [trouma]) is None
    # the other summit does not block the right one either
    entrelor = locale(46174, 'Da Rhêmes Notre Dame', prefix='Cima di Entrelor')
    sort = locale(
        45433, 'Da Rhêmes Notre Dame per il vallone di Sort', prefix='Colle di Sort'
    )
    title = 'Entrelor (Testa di) da Rhemes Notre Dame per il Vallone d’Entrelor'
    assert pick_route(title, SKI, [entrelor, sort])[0] == 46174
    # a hut is not a summit
    refuge = locale(719331, 'Depuis Ruz - Bionaz', prefix='Refuge Crête Sèche')
    assert pick_route('Crête Sèche (Colle di) da Ruz', SKI, [refuge]) is None


def test_the_summit_is_not_a_route_word_in_gulliver_titles():
    assert title_summit('Giradili (Punta) – Wolfgang Gullich') == 'Punta Giradili'
    assert title_summit('Rocher Blanc, Par la Combe Madame') == 'Rocher Blanc'
    assert title_summit('Poncione di Val Piana da All’Acqua') == 'Poncione di Val Piana'
    assert title_summit('Face nord') is None
    assert title_summit('Pic, ') is None
    rows = [locale(1, 'Wolfgang Gullich', prefix='Punta Giradili')]
    assert pick_route('Giradili (Punta) – Wolfgang Gullich', SKI, rows) == (1, 1.0)


def test_a_kind_of_route_is_one_word_whatever_the_language():
    rows = [
        locale(1, 'Arête W', prefix='Pointe Falinère'),
        locale(2, 'Couloir W', prefix='Pointe Falinère'),
        locale(3, 'Face W', prefix='Pointe Falinère'),
    ]
    assert pick_route('Falinère (Punta), cresta Ovest', SKI, rows) == (1, 1.0)
    assert pick_route('Falinère (Punta), canale Ovest', SKI, rows) == (2, 1.0)
    assert pick_route('Falinère: Westwand', SKI, rows) == (3, 1.0)
    # a slope is not a face
    assert pick_route('Falinère (Punta), versante Ovest', SKI, rows) is None


def test_compass_words_merge_within_a_phrase_only():
    assert words('Versant Nord Est') == words('Versant NE')
    assert words('Pointe Sud, Est') == {'pointe', 'S', 'E'}
    assert words('Couloir en Y') == {'COULOIR', 'y'}


def test_a_comma_in_brackets_is_no_phrase_break():
    assert words('Voie Bibollet (Facette Nord, des arêtes)') == words('Voie Bibollet')
