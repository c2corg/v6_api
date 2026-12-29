"""The suggestions of a locale (linksuggest.analyse), on a small index."""

import pytest

from c2corg_api.linksuggest.analyse import (
    ADD,
    BLOCK,
    CHECK,
    HIGH,
    RETARGET,
    analyse_locale,
    context,
)
from c2corg_api.linksuggest.index import Index, Target, target_keys

# a place around 46°N in Web Mercator (metres): 1 km is about 1 440 m
X, Y = 700_000, 5_780_000
KM = 1440


def at(km_east):
    return (X + km_east * KM, Y)


def make_index(targets, documents=()):
    """Build an index.

    targets: {id: (Target, point, [associated])};
    documents: {id: (type, point, [associated])}.
    """
    # the documents first: setting a document replaces its associations
    index = Index()
    for doc_id, (doc_type, point, associated) in dict(documents).items():
        index.set_document(doc_id, doc_type, point, associated)
    for doc_id, (target, point, associated) in targets.items():
        index.update_target(doc_id, target)
        index.set_document(doc_id, target.doc_type, point, associated)
    return index


def summit(title, **titles):
    return Target('w', {'fr': title, **titles}, waypoint_type='summit')


def waypoint(title, waypoint_type):
    return Target('w', {'fr': title}, waypoint_type=waypoint_type)


def adds(suggestions):
    return [
        (s.target_id, s.matched, s.rule, s.level)
        for s in suggestions
        if s.action == ADD
    ]


def suggest(index, text, doc_id=1, lang='fr', cap_rates=None, **kwargs):
    return analyse_locale(
        index, cap_rates or {}, doc_id, lang, {'description': text}, **kwargs
    )


def route_index(*targets, near=(), far=()):
    """A route (1) associated with waypoints (10, 11...), others near or far."""
    entries = {}
    for i, target in enumerate(targets):
        entries[10 + i] = (target, at(1), [1])
    for i, target in enumerate(near):
        entries[20 + i] = (target, at(5), [])
    for i, target in enumerate(far):
        entries[30 + i] = (target[0], at(target[1]), [])
    return make_index(entries, {1: ('r', at(0), [])})


def test_associated_full_name():
    index = route_index(summit('Aiguille du Midi'))
    result = suggest(index, "Monter à l'Aiguille du Midi par l'arête.")
    assert adds(result) == [(10, 'Aiguille du Midi', 'assoc_full', HIGH)]


def test_already_linked():
    index = route_index(summit('Aiguille du Midi'))
    text = "Monter à l'[[waypoints/10|Aiguille]] puis à l'Aiguille du Midi."
    (s,) = suggest(index, text)
    assert (s.matched, s.linked, s.main) == ('Aiguille du Midi', True, True)


def test_near_and_far():
    index = route_index(
        near=[summit('Pointe Isabella')], far=[(summit('Dent Favre'), 20)]
    )
    result = suggest(index, 'Vue sur la Pointe Isabella et la Dent Favre.')
    assert adds(result) == [
        (20, 'Pointe Isabella', 'near_full', HIGH),
        (30, 'Dent Favre', 'far_full', CHECK),
    ]


def test_far_only_when_single_and_within_30_km():
    index = route_index(far=[(summit('Dent Favre'), 20), (summit('Dent Favre'), 25)])
    assert adds(suggest(index, 'Vue sur la Dent Favre.')) == []
    index = route_index(far=[(summit('Dent Favre'), 40)])
    assert adds(suggest(index, 'Vue sur la Dent Favre.')) == []


def test_name_after_the_noun_of_another_feature():
    # "glacier des Diablons" names the glacier, not the summit
    index = route_index(summit('Diablons'))
    assert adds(suggest(index, 'Traverser le glacier des Diablons.')) == []
    assert adds(suggest(index, 'Monter aux Diablons.'))


def test_part_of_a_longer_name():
    index = route_index(waypoint('Torette', 'pass'))
    assert adds(suggest(index, 'Passer au Plan Torette, puis monter.')) == []


def test_title_in_another_language():
    # the cable car is "Aiguille du Midi" only in English: a French text names the
    # summit
    cable_car = Target(
        'w',
        {'fr': "Téléphérique de l'Aiguille du Midi", 'en': 'Aiguille du Midi'},
        waypoint_type='access',
    )
    index = route_index(near=[cable_car, summit('Aiguille du Midi')])
    assert adds(suggest(index, "Vue sur l'Aiguille du Midi.")) == [
        (21, 'Aiguille du Midi', 'near_full', HIGH)
    ]


def test_everyday_words():
    index = route_index(summit('Grand Plan'))
    text = 'Traverser le grand plan herbeux.'
    assert adds(suggest(index, text, cap_rates={'grand plan': 0.1})) == []
    assert adds(suggest(index, text, cap_rates={'grand plan': 0.9}))


ESCALIER = 'l escalier croulant'


def escalier():
    return Target('r', {'fr': "L'escalier croulant"}, {'fr': 'Gorges du Destel'})


@pytest.mark.parametrize(
    ('text', 'matched'),
    [
        ("Après la fissure de l'Escalier croulant.", "l'Escalier croulant"),
        ("La fin de la voie l'escalier Croulant.", "l'escalier Croulant"),
        # in lower case, as most texts write it: maybe not the name
        ("Après la fissure de l'escalier croulant.", None),
        # the capital of a sentence, a line or a heading tells nothing
        ("Escalade. L'Escalier croulant est à droite.", None),
        ("## L'Escalier croulant", None),
        ("Approche\nL'Escalier croulant est à droite.", None),
        ("Approche\r\n  L'Escalier croulant est à droite.", None),
    ],
)
def test_name_mostly_in_lower_case_elsewhere(text, matched):
    expected = [(20, matched, 'near_route_title', HIGH)] if matched else []
    index = route_index(near=[escalier()])
    assert adds(suggest(index, text, cap_rates={ESCALIER: 0.36})) == expected


def test_name_mostly_in_lower_case_elsewhere_associated():
    index = route_index(escalier())
    text = "Après la fissure de l'Escalier croulant."
    assert adds(suggest(index, text, cap_rates={ESCALIER: 0.36})) == [
        (10, "l'Escalier croulant", 'assoc_route_title', HIGH)
    ]


def test_name_mostly_in_lower_case_elsewhere_not_far():
    index = route_index(far=[(summit('Dent Blanche Neige'), 20)])
    text = 'Vue sur la Dent Blanche Neige.'
    rates = {'dent blanche neige': 0.36}
    assert adds(suggest(index, text)) == [(30, 'Dent Blanche Neige', 'far_full', CHECK)]
    assert adds(suggest(index, text, cap_rates=rates)) == []


def test_name_mostly_in_lower_case_elsewhere_with_one_significant_word():
    index = route_index(summit('Grand Plan'))
    text = 'Monter par le Grand Plan.'
    assert adds(suggest(index, text, cap_rates={'grand plan': 0.1})) == []
    # the face of any mountain
    index = route_index(Target('r', {'es': 'Cara Este'}, {'es': 'Aiguillette'}))
    text = 'Las vías de la Cara Este.'
    assert adds(suggest(index, text, lang='es'))
    assert adds(suggest(index, text, lang='es', cap_rates={'cara este': 0.28})) == []
    # a direction in one letter
    index = route_index(Target('r', {'fr': 'Couloir N de la Blanche'}))
    text = 'Descendre par le Couloir N de la Blanche.'
    rates = {'couloir n de la blanche': 0.28}
    assert adds(suggest(index, text))
    assert adds(suggest(index, text, cap_rates=rates)) == []


def test_short_name_of_an_associated_waypoint_only():
    index = route_index(summit('Pointe de la Galise'))
    assert adds(suggest(index, 'Monter à la Galise.')) == [
        (10, 'Galise', 'assoc_short', CHECK)
    ]
    index = route_index(near=[summit('Pointe de la Galise')])
    assert adds(suggest(index, 'Monter à la Galise.')) == []


def test_route_titles():
    index = route_index(
        Target('r', {'fr': 'Couloir du Gardien'}, {'fr': 'Aiguille Verte'}),
        Target('r', {'fr': 'Face N'}, {'fr': 'Mont Blanc'}),
    )
    text = 'Descendre par le Couloir du Gardien, ou par la Face N.'
    assert adds(suggest(index, text)) == [
        (10, 'Couloir du Gardien', 'assoc_route_title', HIGH)
    ]
    # "Face N" alone is no name, "Mont Blanc Face N" is
    assert set(target_keys(index.targets[11])) == {'mont blanc face n'}


def test_every_mention_the_main_one_not_in_headings_nor_summary():
    index = route_index(summit('Aiguille du Midi'))
    fields = {
        'summary': "Belle course à l'Aiguille du Midi.",
        'description': "## Aiguille du Midi\nDepuis l'Aiguille du Midi, descendre. "
        "Revenir à l'Aiguille du Midi.",
    }
    found = analyse_locale(index, {}, 1, 'fr', fields)
    assert [s.field for s in found] == ['summary'] + ['description'] * 3
    assert all(
        fields[s.field][s.start : s.end] == 'Aiguille du Midi' and not s.linked
        for s in found
    )
    assert [s.main for s in found] == [False, False, True, False]
    # only in the summary: there
    (s,) = analyse_locale(index, {}, 1, 'fr', {'summary': fields['summary']})
    assert s.main


def test_mentions_of_a_document_linked_already():
    index = route_index(summit('Aiguille du Midi'))
    for link in (
        '[[waypoints/10|Aiguille du Midi]]',
        '[le sommet](https://www.camptocamp.org/waypoints/10)',
    ):
        text = f"Voir l'Aiguille du Midi. Puis {link}. Revenir à l'Aiguille du Midi."
        found = suggest(index, text)
        assert [(s.action, s.target_id, s.linked) for s in found] == [
            (ADD, 10, True)
        ] * 2


def test_main_mention_is_a_high_one():
    index = route_index(summit('Pointe de la Galise'))
    text = 'Vue sur la Galise. Monter à la Pointe de la Galise.'
    found = suggest(index, text)
    assert [(s.matched, s.level, s.main) for s in found] == [
        ('Galise', CHECK, False),
        ('Pointe de la Galise', HIGH, True),
    ]


def test_feedback_per_name():
    index = route_index(summit('Aiguille du Midi'))
    text = "Monter à l'Aiguille du Midi."
    assert adds(suggest(index, text, key_levels={'aiguille du midi': BLOCK})) == []
    assert adds(suggest(index, text, key_levels={'aiguille du midi': CHECK})) == [
        (10, 'Aiguille du Midi', 'assoc_full', CHECK)
    ]


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('Du parking, suivre le sentier.', 'parking'),
        ('Se garer. Depuis le parking, monter.', 'parking'),
        ('Du parking de la gare, monter.', None),
        ('Du parking supérieur, monter.', None),
    ],
)
def test_generic_word(text, expected):
    index = route_index(waypoint('Les Bossons', 'access'))
    result = [s for s in suggest(index, text) if s.rule.startswith('generic')]
    if expected is None:
        assert result == []
    else:
        (s,) = result
        assert (s.target_id, s.matched, s.rule, s.level) == (
            10,
            expected,
            'generic_parking',
            HIGH,
        )


def test_generic_word_follows_the_level_of_its_name():
    index = route_index(waypoint('Les Bossons', 'access'))
    text = 'Du parking, monter.'
    key = next(s.key for s in suggest(index, text) if s.rule == 'generic_parking')
    blocked = suggest(index, text, key_levels={key: BLOCK})
    assert [s for s in blocked if s.rule.startswith('generic')] == []
    checked = suggest(index, text, key_levels={key: CHECK})
    assert [s.level for s in checked if s.rule.startswith('generic')] == [CHECK]


def test_generic_word_at_every_mention():
    index = route_index(waypoint('Les Bossons', 'access'))

    def found(text):
        return [
            (s.matched, s.linked, s.main)
            for s in suggest(index, text)
            if s.rule.startswith('generic')
        ]

    assert found('Du parking, monter. Revenir au parking.') == [
        ('parking', False, True),
        ('parking', False, False),
    ]
    # the others still once one is linked
    text = 'Du [[waypoints/10|parking]], monter. Revenir au parking.'
    assert found(text) == [('parking', True, True)]
    # its words with their article too
    text = '[[waypoints/10|Le parking]] : monter. Revenir au parking.'
    assert found(text) == [('parking', True, True)]
    # not when the text names the place, linked or not
    for name in (
        'Les Bossons',
        '[[waypoints/10|Les Bossons]]',
        '[[waypoints/10|Parking de la gare]]',
        '[ici](https://www.camptocamp.org/waypoints/10)',
    ):
        assert found(f'Se garer : {name}. Revenir au parking.') == []


def test_generic_word_needs_a_single_waypoint_of_its_kind():
    index = route_index(
        waypoint('Les Bossons', 'access'), waypoint('Le Tour', 'access')
    )
    assert [
        s for s in suggest(index, 'Du parking, monter.') if s.rule.startswith('generic')
    ] == []


def test_generic_word_another_place_named_before():
    index = route_index(waypoint('Lac Blanc', 'lake'))
    text = "Passer le lac de Ciomfu. Traverser l'exutoire du lac."
    assert [s for s in suggest(index, text) if s.rule.startswith('generic')] == []


def test_generic_summit_not_in_routes():
    index = route_index(summit('Le Buet'))
    assert [
        s
        for s in suggest(index, 'Du sommet, descendre.')
        if s.rule.startswith('generic')
    ] == []
    index = make_index({10: (summit('Le Buet'), at(1), [1])}, {1: ('c', None, [])})
    assert [s.rule for s in suggest(index, 'Du sommet, descendre.')] == [
        'generic_summit'
    ]


def test_links_written_several_times_stay():
    index = route_index(summit('Aiguille du Midi'))
    link = '[[waypoints/10|Aiguille du Midi]]'
    assert suggest(index, f"Monter à l'{link}. Redescendre de l'{link}.") == []


def test_links_to_other_documents_not_retargeted():
    """A link to an image or an outing named as a waypoint: left alone."""
    index = make_index(
        {11: (waypoint('Col des Écrins', 'pass'), at(1), [1])},
        {1: ('r', at(0), [])},
    )
    for link in ('images', 'outings'):
        text = (
            f'Voir [[{link}/20|la photo]] du [[{link}/20|Col des Écrins]], '
            f'puis [[{link}/20|la photo]].'
        )
        found = [s for s in suggest(index, text) if s.action != 'add']
        assert found == []


def test_retarget_by_the_type_of_each_link():
    """The same id linked as a route and as an image: only the route retargeted."""
    index = make_index(
        {
            10: (
                Target('r', {'fr': 'Versant W'}, {'fr': 'Col des Écrins'}),
                at(1),
                [1],
            ),
            11: (waypoint('Col des Écrins', 'pass'), at(1), [1]),
        },
        {1: ('r', at(0), [])},
    )
    for first, last in (('routes', 'images'), ('images', 'routes')):
        text = (
            f'Par le [[{first}/10|Versant W]], puis le '
            f'[[{last}/10|Col des Écrins]], puis le [[{first}/10|Col des Écrins]].'
        )
        found = [s for s in suggest(index, text) if s.action == RETARGET]
        assert [text[s.start : s.end] for s in found] == [
            '[[routes/10|Col des Écrins]]'
        ]


def test_profiles_linked_twice_left_alone():
    """The profiles are no source nor target: not their links either."""
    index = make_index(
        {11: (waypoint('Col des Écrins', 'pass'), at(1), [1])},
        {1: ('r', at(0), [])},
    )
    for link in ('profiles', 'users'):
        text = (
            f'Ouverte par [[{link}/20|Jean]], puis [[{link}/20|Jean]] et '
            f'[[{link}/20|Col des Écrins]].'
        )
        assert [s for s in suggest(index, text) if s.action != 'add'] == []


def test_retarget():
    index = make_index(
        {
            10: (
                Target('r', {'fr': 'Versant W'}, {'fr': 'Col des Écrins'}),
                at(1),
                [1],
            ),
            11: (waypoint('Col des Écrins', 'pass'), at(1), [1]),
        },
        {1: ('r', at(0), [])},
    )
    text = 'Par le [[routes/10|Versant W]], puis le [[routes/10|Col des Écrins]].'
    (s,) = [s for s in suggest(index, text) if s.action == RETARGET]
    assert (s.target_id, s.current_target_id, s.matched) == (11, 10, 'Col des Écrins')


@pytest.mark.parametrize(
    ('line', 'kind'),
    [
        ('## Descente', 'heading'),
        ('L#1 | 5c | dalle', 'pitch'),
        ('| a | b |', 'table'),
        ('- un point', 'list'),
        ('1. un point', 'list'),
        ('Un texte.', 'text'),
    ],
)
def test_context(line, kind):
    assert context(f'avant\n{line}\naprès', len('avant\n') + 2) == kind


def test_update_target():
    index = route_index(summit('Aiguille du Midi'))
    index.update_target(10, summit('Mont Blanc du Tacul'))
    assert 'aiguille du midi' not in index.index
    assert 'mont blanc du tacul' in index.index
    index.update_target(10, None)
    assert not index.index


def test_mask_keeps_the_offsets_and_blanks_what_is_not_text():
    from c2corg_api.linksuggest.names import mask

    text = (
        'Voir [[waypoints/1|Refuge du Carro]], <b>gras</b>, '
        '[lien](https://x.org/a_(b)), '
        '[img=12 right]Le [[waypoints/2|Carro]][/img] [img=3/] '
        '[video]https://y[/video] `code` www.site.fr. Fin [non fermé <ouvert'
    )
    masked = mask(text)
    assert len(masked) == len(text)
    assert masked.split() == [
        'Voir',
        ',',
        'gras',
        ',',
        ',',
        'Fin',
        '[non',
        'fermé',
        '<ouvert',
    ]


@pytest.mark.parametrize(
    ('text', 'left'),
    [
        # indented code, after a blank line, a heading or at the start
        ('Avant\n\n    code\n    code\nAprès', 'Avant Après'),
        ('Avant\r\n\r\n    code\r\n\r\n    code\r\n\r\nAprès', 'Avant Après'),
        ('### Titre\n    code\n\n\tcode', '### Titre'),
        ('    code', ''),
        # not code: the next line of a paragraph, or of an item of a list
        ('Avant\n    suite', 'Avant suite'),
        ('* item\n\n    suite\n\n    fin', '* item suite fin'),
        ('* item\n\nTexte\n\n    code', '* item Texte'),
        # a quote runs to the next blank line
        ('Avant\n> cité\ncité\n\nAprès', 'Avant Après'),
        ('> cité\n>\n> cité\n\nAprès', 'Après'),
        ('> cité\n## Titre', '## Titre'),
        ('5 > 4 mètres', '5 > 4 mètres'),
        # HTML and fences
        ('a <blockquote>cité <b>x</b>\n\ncité</blockquote> b', 'a b'),
        ('a <PRE class="x">code</pre> b <code>code</code> c', 'a b c'),
        ('a\n```\ncode\n\ncode\n```\nb', 'a b'),
        ('<blockquote>a <blockquote>b</blockquote> c</blockquote> d', 'd'),
        ('<pre>\n> code\n</pre>\nAprès', 'Après'),
        # the first one never closed: no block
        ('<pre>a <pre>b</pre> c', 'a c'),
        # code which looks like a quote, in a list, in a nested one
        ('    > code\nAprès', 'Après'),
        ('* item\n\n        code\n\n    suite', '* item suite'),
        ('* a\n    * b\n\n        suite\n\n            code', '* a * b suite'),
        ('* item\n\n    > cité', '* item'),
        # a quote in an alert banner
        ('!!!! > cité\nAprès', 'Après'),
        ('!! Attention\n!! suite\nAprès', '!! Attention !! suite Après'),
        ('!!!! > cité\n!!!! cité\n!! Attention', '!! Attention'),
        # tags shown in inline code, and code in a block
        ('`<code>` texte `</code>`', 'texte'),
        ('<pre>`</pre> texte', 'texte'),
        ('``code`` texte ``code``', 'texte'),
        ('``<pre>`` texte ``</pre>``', 'texte'),
        ('``<pre>`x`` texte ``</pre>``', 'texte'),
        ('``code `code` code`` texte', 'texte'),
        ('```code ``code`` code``` texte', 'texte'),
        # a > in an attribute
        ("<pre title='>'>a</pre> texte", 'texte'),
        # an alert banner is text
        ('!! Attention', '!! Attention'),
    ],
)
def test_mask_of_quotes_and_code(text, left):
    from c2corg_api.linksuggest.names import mask

    masked = mask(text)
    assert len(masked) == len(text)
    assert masked.count('\n') == text.count('\n')
    assert ' '.join(masked.split()) == left


@pytest.mark.parametrize('block', ['> {}', '    {}', '<pre>{}</pre>'])
def test_no_suggestion_in_quotes_and_code(block):
    index = route_index(summit('Pointe de la Galise'), waypoint('Carro', 'access'))
    name = 'la Pointe de la Galise, depuis le parking'
    quoted = block.format(name)
    assert adds(suggest(index, name))
    assert suggest(index, quoted) == []
    # the mention out of the block is linked, the other is not proposed
    text = f'{quoted}\n\nMonter à {name}.'
    found = suggest(index, text)
    assert found
    assert all(s.start > len(quoted) for s in found)


def test_a_tag_in_an_attribute_opens_no_block():
    index = route_index(summit('Pointe de la Galise'))
    text = '<b title="<pre>">a</b> la Pointe de la Galise <b title="</pre>">b</b>'
    assert adds(suggest(index, text))


def test_name_not_over_a_blanked_part():
    index = route_index(summit('Pointe de la Galise'))
    assert adds(suggest(index, 'Monter à la Pointe de la Galise'))
    for between in (
        '`x`',
        '<code>x</code>',
        '<blockquote>x</blockquote>',
        '<b>',
        '[[routes/1|x]]',
    ):
        # but its shorter name, in one part
        found = suggest(index, f'Monter à la Pointe {between} de la Galise')
        assert [s.matched for s in found] == ['Galise']


@pytest.mark.parametrize(
    'block', ['`x`', '<blockquote>x</blockquote>', '<blockquote></blockquote>']
)
def test_words_over_a_block_do_not_go_with_a_name(block):
    index = route_index(summit('Pic des Diablons'), summit('Mont Blanc'))
    # part of a longer name, or the name of another feature, but over the block
    assert suggest(index, 'Vers le Mont Blanc Descendre') == []
    assert adds(suggest(index, f'Vers le Mont Blanc {block} Descendre'))
    assert suggest(index, 'Vers le glacier Mont Blanc') == []
    assert adds(suggest(index, f'Vers le glacier {block} Mont Blanc'))
    # a tag is no word
    assert suggest(index, 'Vers le glacier <b>Mont Blanc</b>') == []


@pytest.mark.parametrize('block', ['`x`', '<blockquote>x</blockquote>'])
def test_words_over_a_block_do_not_go_with_a_generic_word(block):
    index = route_index(waypoint('Carro', 'access'))
    # another car park, but over the block
    for after in ('Descendre', 'de la gare'):
        assert suggest(index, f'Du parking {after}') == []
        found = suggest(index, f'Du parking {block} {after}')
        assert [s.matched for s in found] == ['parking']
    # nor the article before
    assert suggest(index, f'Du {block} parking, monter.') == []


def test_mask_of_unclosed_openings_is_linear():
    import time

    from c2corg_api.linksuggest.names import mask

    # the editor sends its texts as typed: 200 000 characters at most
    for opening in (
        '[',
        '[[',
        '<',
        '[img]',
        '[video]',
        '[x](',
        '[[a|',
        '<pre>',
        '<pre><code>',
        '<pre></pre>',
        '`<pre>',
        '``',
        '``x',
        '``x`',
        '``x```',
        '```x``',
        '````x`',
        '<pre>`',
        '<b "',
        '<b "x" ',
        '<b title="" x',
        '<b \'"',
        '> ',
        '\n    x',
    ):
        text = opening * (200_000 // len(opening))
        started = time.perf_counter()
        assert len(mask(text)) == len(text)
        assert time.perf_counter() - started < 1


def test_links_of_too_long_ids_are_not_links():
    from c2corg_api.linksuggest.names import linked_targets

    long_id = '1' * 5000
    text = f'[[waypoints/{long_id}|Carro]] camptocamp.org/waypoints/{long_id}'
    assert linked_targets(text) == set()
    assert linked_targets('[[waypoints/12|Carro]] camptocamp.org/routes/34') == {12, 34}


def test_a_link_with_a_bracket_in_its_label_is_masked_whole():
    from c2corg_api.linksuggest.names import linked_targets, mask

    text = '[[waypoints/1|Refuge du Carro [2]]] et'
    assert linked_targets(text) == {1}
    assert mask(text).split() == [']', 'et']


def test_links_of_unclosed_openings_are_read_in_linear_time():
    import time

    from c2corg_api.linksuggest.names import linked_targets

    for opening in ('[[a/1', '[[a/1|', '[[a/1|x[', 'camptocamp.org/a/1'):
        text = opening * (200_000 // len(opening))
        started = time.perf_counter()
        linked_targets(text)
        assert time.perf_counter() - started < 1
