"""The compact index of the names (linksuggest.index)."""

from c2corg_api.linksuggest.index import Index, Names, Target


def test_target_compared_by_value():
    route = Target('r', {'fr': 'Face N', 'en': 'N face'}, {'fr': 'Mont Blanc'})
    same = Target('r', {'en': 'N face', 'fr': 'Face N'}, {'fr': 'Mont Blanc'})
    assert route == same
    assert route != Target('r', {'fr': 'Face N'}, {'fr': 'Mont Blanc'})
    assert route.titles == {'fr': 'Face N', 'en': 'N face'}
    assert route.prefixes == {'fr': 'Mont Blanc'}
    assert route.title('en') == 'N face'
    assert route.title('de') is None
    assert Target('w', {'fr': 'Galise'}, waypoint_type='summit').prefixes == {}


def test_targets_share_their_strings():
    one = Target('r', {'fr': ''.join(['Voie ', 'normale'])})
    other = Target('r', {'fr': ''.join(['Voie no', 'rmale'])})
    assert one.title('fr') is other.title('fr')


def test_candidates_of_a_key_of_several_targets():
    index = Index()
    index.update_target(
        1, Target('w', {'fr': 'Aiguille Percée'}, waypoint_type='summit')
    )
    index.update_target(2, Target('w', {'fr': 'Aiguille Percée'}, waypoint_type='hut'))
    assert index.candidates('aiguille percee') == {1: 'full', 2: 'full'}
    index.update_target(1, None)
    assert index.candidates('aiguille percee') == {2: 'full'}
    assert index.candidates('unknown') == {}


def test_route_title_of_a_waypoint_key_not_a_candidate():
    index = Index()
    index.update_target(1, Target('w', {'fr': 'Arolla'}, waypoint_type='village'))
    index.update_target(2, Target('r', {'fr': 'Arolla'}, {'fr': 'Pigne'}))
    assert index.candidates('arolla') == {1: 'full'}


def test_target_renamed_after_the_names_loaded():
    """The name matched is the one of the target loaded, not an older one."""
    names = Names()
    names.add(1, Target('w', {'fr': 'Pointe de la Galise'}, waypoint_type='summit'))
    index = Index(names)
    index.set_target(1, Target('w', {'fr': 'Pointe Rousse'}, waypoint_type='summit'))
    assert index.candidates('pointe de la galise') == {}


def test_variant_of_the_target_loaded():
    """A name full when loaded, short since a rename: the variant is short."""
    names = Names()
    names.add(1, Target('w', {'fr': 'Galise'}, waypoint_type='summit'))
    index = Index(names)
    index.set_target(
        1, Target('w', {'fr': 'Pointe de la Galise'}, waypoint_type='summit')
    )
    assert names.candidates('galise') == {1: 'full'}
    assert index.candidates('galise') == {1: 'short'}


def test_places_and_associations():
    index = Index()
    index.set_document(1, 'w', (700_000.5, 5_780_000.25), [2, 3])
    index.set_document(2, 'r', None, [1])
    assert index.point(1) == (700_000.5, 5_780_000.25)
    assert index.point(2) is None
    assert sorted(index.associated(1)) == [2, 3]
    assert list(index.associated(3)) == [1]
    assert index.neighbours(2) == {1: 1, 3: 2}
    # a document removed leaves the associations of the others
    index.set_document(1, None, None, ())
    assert list(index.associated(2)) == []
    assert list(index.associated(3)) == []
    assert index.point(1) is None


def test_associations_loaded_at_once():
    index = Index()
    for doc_id in (1, 2):
        index.set_document(doc_id, 'w', None, ())
    # twice, both ways, with itself, and between two documents not indexed
    index.load_associations([(1, 2), (2, 1), (1, 1), (1, 5), (8, 9)])
    assert list(index.associated(1)) == [2, 5]
    assert list(index.associated(2)) == [1]
    assert list(index.associated(5)) == [1]
    assert list(index.associated(8)) == []


def test_candidates_in_a_fixed_order():
    """The matching keeps the first of the targets it ranks the same."""
    index = Index()
    index.update_target(9, Target('w', {'fr': 'Aiguille Percée'}, waypoint_type='hut'))
    index.update_target(5, Target('w', {'fr': 'Aiguille Percée'}, waypoint_type='hut'))
    index.update_target(1, Target('w', {'fr': 'Pointe Percée'}, waypoint_type='summit'))
    index.update_target(3, Target('w', {'fr': 'Percée'}, waypoint_type='summit'))
    # the lowest id first, whatever the order of indexing
    assert list(index.candidates('aiguille percee')) == [5, 9]
    # a full name before the short ones
    assert list(index.candidates('percee').items()) == [
        (3, 'full'),
        (1, 'short'),
        (5, 'short'),
        (9, 'short'),
    ]


def test_names_removed_with_or_without_the_old_targets():
    galise = Target('w', {'fr': 'Pointe de la Galise'}, waypoint_type='summit')
    other = Target('w', {'fr': 'Aiguille de la Galise'}, waypoint_type='summit')
    names = Names()
    names.add(1, galise)
    names.add(2, other)
    assert names.ids('galise') == [1, 2]
    # the old target unknown: its keys looked for
    assert names.remove({1}) == {'pointe de la galise', 'galise'}
    assert names.ids('galise') == [2]
    assert names.ids('pointe de la galise') == ()
    # known: its keys computed
    assert names.remove({2}, {2: other}) == {'aiguille de la galise', 'galise'}
    assert len(names) == 0


def test_candidates_loaded_only():
    """A target in the names, merged since they were loaded, is no candidate."""
    names = Names()
    galise = Target('w', {'fr': 'Pointe de la Galise'}, waypoint_type='summit')
    names.add(1, galise)
    names.add(2, galise)
    index = Index(names)
    index.set_target(1, galise)
    assert index.candidates('pointe de la galise') == {1: 'full'}
    assert names.candidates('pointe de la galise') == {1: 'full', 2: 'full'}


def test_stale_waypoint_does_not_hide_a_loaded_route():
    """A waypoint merged since the names were loaded: the route is a candidate."""
    names = Names()
    arolla = Target('w', {'fr': 'Arolla'}, waypoint_type='village')
    route = Target('r', {'fr': 'Arolla'}, {'fr': 'Pigne'})
    names.add(1, arolla)
    names.add(2, route)
    index = Index(names)
    index.set_target(2, route)
    assert index.candidates('arolla') == {2: 'route_title'}
    index.set_target(1, arolla)
    assert index.candidates('arolla') == {1: 'full'}
