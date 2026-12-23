"""Relevance regression tests of the title search (the search box)."""

# Each case is a query typed by a user, taken from a forum report, with what
# the user expected. The corpus holds the expected documents and the unrelated
# titles that used to outrank them ("decoys"). A failing case means a change of
# the query, the analyzers or the mapping brought an old complaint back.
#
# Sources:
#
# - [342561] https://forum.camptocamp.org/t/342561
#   "[Bug] Recherche topoguide - résultats non pertinents" (2025)
# - [319862] https://forum.camptocamp.org/t/319862
#   "Topoguide - recherche par chaîne de caractères dans le titre plus assez
#   sélective" (2023)
#
# - [search review 2026-12] the relevance review of the search box (glued
#   letters and digits, numbers, words that do not match the title, quality):
#   see CASES
#
# Cases with the source 'own' are not reported problems but behaviours users
# rely on (accents, elisions, stemming, titles in another language...).
#
# To add a case: add the documents to CORPUS (keep the real titles, decoys
# included) and a Case to CASES, citing its source.
#
# The corpus is small: term frequencies differ a lot from the production
# index, so a case passing here may still rank badly in production (e.g.
# "Lau Bij" passes even with the query used before 2026-11-11). Prefer
# assertions on what must be absent over fine-grained ranking.

import datetime
from dataclasses import dataclass, field
from urllib.parse import urlencode

import pytest

from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.article import Article
from c2corg_api.models.association import Association
from c2corg_api.models.book import Book
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.topo_map import TopoMap
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests.search import reset_search_index

# what the search box of the UI asks for
LIMIT = 10


@dataclass(frozen=True)
class Doc:
    """A document of the corpus: a waypoint ('w'), a route ('r'), an area ('a'), a
    book ('b'), an article ('c') or a map ('m').
    """

    type: str
    # {lang: title}, or {lang: (title_prefix, title)} for a route
    titles: dict
    quality: str | None = None
    # the keys of the areas of the document (see `context`), of the routes of a
    # waypoint, the number of outings of a route
    areas: tuple = ()
    routes: tuple = ()
    outings: int = 0
    # what the model needs more: waypoint_type, activities, author, summary...
    fields: dict = field(default_factory=dict)


def _wp(title, quality=None, areas=(), routes=(), wtype='summit', **others):
    return Doc(
        'w',
        {'fr': title, **others},
        quality,
        areas,
        routes,
        fields={'waypoint_type': wtype},
    )


def _route(
    prefix,
    title,
    quality=None,
    areas=(),
    outings=0,
    activities=('mountain_climbing',),
    route_types=(),
):
    fields = {'activities': list(activities)}
    if route_types:
        fields['route_types'] = list(route_types)
    return Doc(
        'r', {'fr': (prefix, title)}, quality, areas, outings=outings, fields=fields
    )


def _area(title):
    return Doc('a', {'fr': title}, fields={'area_type': 'range'})


def _article(title, summary, description):
    return Doc(
        'c',
        {'fr': title},
        fields={'summary': summary, 'description': description},
    )


CORPUS = {
    # [342561] "Lau Bij": "Lau" matched "Laura", "Bij" matched "Bijou",
    # "Biju" or, stemmed, "bivouac"; the route was not in the results
    'lau_bij': _route('Cogne - Valeille', 'Lau Bij'),
    'laura': _route('Pointe Laura', 'Voie normale'),
    'bijou': _route('Aiguille du Bijou', 'Arête sud'),
    'biju': _route('Piz Biju', 'Face nord'),
    'bivouac_lama': _route('Bivouac du Lama', 'Par le vallon'),
    'cogne': _wp('Cogne'),
    # [342561] "Olan": the routes of the Olan came far down the list, the
    # "O" looked ignored
    'olan': _wp('Olan'),
    'olan_normale': _route('Olan', "Voie normale par le refuge de l'Olan"),
    'olan_nw': _route('Olan', 'Pilier nord-ouest'),
    'col_lans': _wp('Col de Lans'),
    'lanchatra': _wp('Lanchâtra'),
    'pic_lan': _wp('Pic de Lan'),
    # [319862] "Aiguille du Midi" also found "Aiguilles du Diable - Pointe
    # Médiane"; "L'Aiguillon" gave 36 results instead of 4
    'aiguille_midi': _wp('Aiguille du Midi'),
    'aiguilles_diable': _wp('Aiguilles du Diable - Pointe Médiane'),
    'aiguillon': _wp("L'Aiguillon"),
    'aiguillon_route': _route("L'Aiguillon", 'Arête est'),
    'aiguille_verte': _wp('Aiguille Verte'),
    'grande_hoche': _wp('Col de la Grande Hoche'),
    # [319862] "(GRV)" found "Grenoble", "Gavarnie", "Grand Combin"...
    'grv': _route('Saas-Fee', 'Grande Randonnée Valaisanne (GRV)'),
    'grenoble': _wp('Grenoble'),
    'gavarnie': _wp('Gavarnie'),
    'grand_combin': _wp('Grand Combin'),
    # [319862] "Goléon" did not find the Goléon, "Refuge du Goleon" did
    'refuge_goleon': _wp('Refuge du Goléon'),
    'aiguille_goleon': _wp('Aiguille du Goléon'),
    'galibier': _wp('Col du Galibier'),
    # [319862] "colonney" found "Volonne"
    'colonney': _wp('Colonney'),
    'volonne': _wp('Volonne'),
    # [319862] "Sormiuo" (a typo) found "Bormio"
    'sormiou': _wp('Calanque de Sormiou'),
    'bormio': _wp('Bormio'),
    # [319862] "saleve"
    'saleve': _wp('Salève'),
    'salle': _wp('Pointe de la Salle'),
    # [319862] "cog" found Cogne "far away", after "col..."
    'col_croix': _wp('Col de la Croix'),
    'col_coq': _wp('Col du Coq'),
    # [319862] "Matterhorn" must find the Cervin, whatever the language
    'cervin': _wp('Cervin', en='Matterhorn', it='Cervino', de='Matterhorn'),
    # own cases: behaviours users rely on, not reported yet
    'barre_ecrins': _wp('Barre des Écrins'),
    'dome_ecrins': _wp('Dôme de Neige des Écrins'),
    'ecrins_normale': _route('Barre des Écrins', 'Voie normale'),
    'mb_normale': _route('Mont Blanc', 'Voie normale par le Goûter'),
    'barre_noire': _wp('Barre Noire'),
    'dent_herens': _wp("Dent d'Hérens"),
    'dent_blanche': _wp('Dent Blanche'),
    'aiguilles_rouges': _wp("Aiguilles Rouges d'Arolla"),
    'lavaredo': Doc('w', {'it': 'Cima Grande di Lavaredo'}),
    'montana_negra': Doc('w', {'es': 'Montaña Negra'}),
    'grunhorn': Doc('w', {'de': 'Gross Grünhorn'}),
    'st_jean': _wp('Saint-Jean-de-Maurienne'),
    'jorasses': _wp('Grandes Jorasses'),
    'grande_casse': _wp('Grande Casse'),
    # [search review 2026-12] "GR20" found every title with a "20" (2103
    # waypoints in production), "Albert1er" every "Albert" or "1"
    'gr20': _wp('GR20'),
    'gr54': _route('GR54', "Tour de l'Oisans"),
    'pointe_2000': _wp('Pointe 2000'),
    'grenoble_2020': _wp('Grenoble 2020'),
    'd1091': _route('Col du Lautaret', 'par la D1091'),
    'refuge_albert': _wp('Refuge Albert 1er'),
    'pointe_albert': _wp('Pointe Albert'),
    'lac_1er_mai': _wp('Lac du 1er Mai'),
    # [search review 2026-12] "Mont Buet" found one unrelated route and not
    # the summit, "Le Buet"; the other ones are the same kind of case
    'buet': _wp('Le Buet'),
    'buet_route': _route('Le Buet', 'Voie normale'),
    'buet_tours': _route('Col des Tours du Buet', 'Le Tour du Mont Oreb'),
    'oreb': _wp('Mont Oreb'),
    'grepon': _wp('Aiguille du Grépon'),
    'pointe_percee': _wp('Pointe Percée'),
    'cascade_percee': _wp('Cascade de la Percée'),
    'veymont': _wp('Grand Veymont'),
    'petit_veymont': _wp('Petit Veymont'),
    'combin': _wp('Grand Combin de Grafeneire'),
    'pierra_menta': _wp('Pierra Menta'),
    'pierre_menta_route': _route('Pierra Menta', 'Arête sud'),
    'tour_verte': _wp('Tour Verte'),
    'montagne_verte': _wp('Montagne verte', quality='empty'),
    'aiguille_verte_fine': _wp('Aiguille Verte', quality='fine'),
    'everest': _route('Everest', 'Voie normale', quality='fine'),
    'everest_empty': _route('Everest', 'Face nord-est', quality='empty'),
    # [search index 2026-12] A: the abbreviations and the orientations of the titles
    'stelvio': _wp('Stelvio'),
    'ste_victoire': _wp('Sainte-Victoire'),
    'victoria': _wp('Victoria'),
    'mb_wp': _wp('Mont Blanc'),
    'eiger_nord': _route('Eiger', 'Face Nord'),
    'eiger_n': _route('Eiger', 'Face N'),
    'eiger_sud': _route('Eiger', 'Face Sud'),
    'eiger_ne': _route('Eiger', 'Arête NE'),
    'couloir_nw': _route('Pointe Sud', 'Couloir NW'),
    'couloir_nord_ouest': _route('Aiguille Rouge', 'Couloir nord-ouest'),
    'couloir_est': _route('Pointe Basse', 'Couloir est'),
    'couloir_o': _route('Pointe Haute', 'Couloir O'),
    'dent_est': _wp("Dent de l'Est"),
    'mont_est': _wp('Mont Estrop'),
    'aig_midi_route': _route('Aig. du Midi', 'Arête des Cosmiques'),
    # [search index 2026-12] B: what a document is about besides its title
    'vercors_area': _area('Vercors'),
    'vanoise_area': _area('Parc national de la Vanoise'),
    'ecrins_area': _area('Massif des Écrins'),
    'mb_area': _area('Massif du Mont-Blanc'),
    'meije_ski': _route(
        'La Meije',
        'Couloir Swan',
        activities=('skitouring',),
        areas=('ecrins_area',),
    ),
    'meije_climb': _route('La Meije', 'Traversée des arêtes', areas=('ecrins_area',)),
    'buet_raquettes': _route(
        'Le Buet', 'Par le col', activities=('snowshoeing',), areas=('mb_area',)
    ),
    'vf_vercors': _route(
        'Roc de Toulau',
        'Secteur sud',
        activities=('via_ferrata',),
        areas=('vercors_area',),
    ),
    'vf_vanoise': _route(
        'Aiguille Doran',
        'Secteur sud',
        activities=('via_ferrata',),
        areas=('vanoise_area',),
    ),
    'climb_vercors': _route('Grand Veymont', 'Face est', areas=('vercors_area',)),
    'ski_vercors': _route(
        'Pic Saint-Michel',
        'Couloir nord',
        activities=('skitouring',),
        areas=('vercors_area',),
    ),
    'hut_vanoise': _wp('Péclet-Polset', wtype='hut', areas=('vanoise_area',)),
    'summit_vanoise': _wp('Dôme de Chasseforêt', areas=('vanoise_area',)),
    'summit_vercors': _wp('Moucherotte', areas=('vercors_area',)),
    'gouter': _wp('Aiguille du Goûter', areas=('mb_area',)),
    # [342561] "Traversée de la Corse": the titles of the traverses of Corsica
    # seldom say "traversée", and "corse" with a typo found "Corne"
    'corse_area': _area('Corse'),
    'hr_corse': _route(
        'Haute Route Corse',
        'Calenzana - Conca',
        activities=('hiking',),
        areas=('corse_area',),
        route_types=('traverse', 'raid'),
    ),
    'bavella_traverse': _route(
        'Bavella - Punta Tafunata',
        'Traversée S → N',
        activities=('rock_climbing',),
        areas=('corse_area',),
        route_types=('loop',),
    ),
    'corne_traverse': _route('Rocher de Corne', 'Traversée Héroïque'),
    'col_corne_traverse': _route(
        'Col de la Corne', 'Traversée Mattes - Combe de Chemine'
    ),
    'corde_raide': _route('Cirque de Gavarnie - 1er Étage', 'La Corde Raide'),
    # the loops, whose titles seldom say "boucle"
    'loop_vercors': _route(
        'Moucherotte',
        'Par les Trois Pucelles',
        activities=('hiking',),
        areas=('vercors_area',),
        route_types=('loop',),
    ),
    'volodia': Doc(
        'b',
        {'fr': 'Alpes du Nord, les plus belles randonnées'},
        fields={'author': 'Volodia Shahshahani', 'editor': 'Glénat', 'activities': []},
    ),
    'map_3333': Doc('m', {'fr': 'Chamonix Mont-Blanc'}, fields={'code': '3333 OT'}),
    # [search index 2026-12] C: the text of the articles, after their title
    'article_snow': _article(
        'Les bases de la neige',
        'Un cours',
        'La [b]nivologie[/b] étudie la neige. Plus: https://example.org/avalanche',
    ),
    'article_title': _article('Nivologie', 'Introduction', 'Les cristaux.'),
    'article_rechappe': _article(
        'Matériel',
        'Les réchappes',
        'Une [url=https://example.org/page]réchappe[/url] est une chute retenue.',
    ),
    'article_other': _article('Autre sujet', 'Rien', 'Pas de rapport.'),
    # [search index 2026-12] D: the popularity breaks the ties of the titles. The
    # unpopular one is the last: without the popularity the greater id wins
    'gran_sasso': _wp('Gran Sasso', routes=('sasso_popular',)),
    'sasso_popular': _route('Gran Sasso', 'Voie normale', outings=12),
    'sasso_unpopular': _route('Gran Sasso', 'Voie normale'),
    'gran_sasso_decoy': _wp('Gran Sasso'),
}


@dataclass(frozen=True)
class Case:
    """A query and what the user expects from it."""

    query: str
    type: str
    source: str
    # the document that must come first
    first: str | None = None
    # documents that must be in the results
    found: tuple = ()
    # documents that must not be in the results
    absent: tuple = ()
    # why the search does not do it yet: the case is expected to fail, and
    # must be turned into a normal case once it passes
    missing: str | None = None


CASES = [
    Case('Lau Bij', 'r', '342561', first='lau_bij'),
    Case('lau bij', 'r', '342561', first='lau_bij'),
    Case('lau bi', 'r', '342561', first='lau_bij'),
    Case('Lau Bij', 'r', '342561', absent=('laura', 'bijou', 'biju', 'bivouac_lama')),
    Case(
        'Olan', 'w', '342561', first='olan', absent=('col_lans', 'lanchatra', 'pic_lan')
    ),
    Case('Olan', 'r', '342561', found=('olan_normale', 'olan_nw')),
    Case(
        'Aiguille du Midi',
        'w',
        '319862',
        first='aiguille_midi',
        absent=('aiguilles_diable',),
    ),
    Case('Aiguille', 'w', '319862', absent=('grande_hoche',)),
    Case(
        "L'Aiguillon",
        'w',
        '319862',
        first='aiguillon',
        absent=('aiguille_verte', 'aiguille_midi'),
    ),
    Case("L'Aiguillon", 'r', '319862', first='aiguillon_route'),
    Case('(GRV)', 'r', '319862', first='grv'),
    Case('(GRV)', 'w', '319862', absent=('grenoble', 'gavarnie', 'grand_combin')),
    Case(
        'Goléon',
        'w',
        '319862',
        found=('refuge_goleon', 'aiguille_goleon'),
        absent=('galibier',),
    ),
    Case('goleon', 'w', '319862', found=('refuge_goleon', 'aiguille_goleon')),
    Case('Refuge du Goleon', 'w', '319862', first='refuge_goleon'),
    Case('colonney', 'w', '319862', first='colonney', absent=('volonne',)),
    Case('Sormiou', 'w', '319862', first='sormiou'),
    Case('Sormiuo', 'w', '319862', first='sormiou', absent=('bormio',)),
    Case('saleve', 'w', '319862', first='saleve', absent=('salle',)),
    Case('cog', 'w', '319862', first='cogne', absent=('col_croix', 'col_coq')),
    Case('Matterhorn', 'w', '319862', first='cervin'),
    Case('Cervino', 'w', '319862', first='cervin'),
    # own cases
    Case(
        'ecrins',
        'w',
        'own',
        found=('barre_ecrins', 'dome_ecrins'),
        absent=('barre_noire',),
    ),
    Case('BARRE DES ECRINS', 'w', 'own', first='barre_ecrins'),
    Case('barre des ecr', 'w', 'own', first='barre_ecrins', absent=('barre_noire',)),
    Case('ecrins barre', 'w', 'own', first='barre_ecrins'),
    Case('ecrins normale', 'r', 'own', first='ecrins_normale', absent=('mb_normale',)),
    Case('herens', 'w', 'own', first='dent_herens', absent=('dent_blanche',)),
    Case("dent d'herens", 'w', 'own', first='dent_herens'),
    Case('dent herens', 'w', 'own', first='dent_herens'),
    Case('aiguille rouge', 'w', 'own', first='aiguilles_rouges'),
    Case('lavaredo', 'w', 'own', first='lavaredo'),
    Case('montana negra', 'w', 'own', first='montana_negra'),
    Case('grunhorn', 'w', 'own', first='grunhorn'),
    Case('grünhorn', 'w', 'own', first='grunhorn'),
    Case('saint jean', 'w', 'own', first='st_jean'),
    Case('st jean', 'w', 'own', first='st_jean'),
    Case('jorases', 'w', 'own', first='jorasses', absent=('grande_casse',)),
    Case('grandes jorasses', 'w', 'own', first='jorasses', absent=('grande_casse',)),
    # [search review 2026-12] A: glued letters and digits
    Case('GR20', 'w', 'search review 2026-12', first='gr20', absent=('pointe_2000',)),
    Case('gr20', 'w', 'search review 2026-12', found=('gr20',), absent=('grenoble',)),
    # on the way to "GR20" and "GR54"
    Case('GR2', 'w', 'search review 2026-12', found=('gr20',), absent=('grenoble',)),
    Case(
        'GR20', 'w', 'search review 2026-12', found=('gr20',), absent=('grenoble_2020',)
    ),
    # the letters are a whole word, the number may be incomplete
    Case('D10', 'r', 'search review 2026-12', found=('d1091',)),
    Case('GR5', 'r', 'search review 2026-12', first='gr54', absent=('grv',)),
    Case(
        'Albert1er',
        'w',
        'search review 2026-12',
        first='refuge_albert',
        absent=('pointe_albert', 'lac_1er_mai'),
    ),
    # C: the generic words are optional when the strict search finds nothing good
    Case(
        'Mont Buet',
        'w',
        'search review 2026-12',
        first='buet',
        absent=('oreb', 'pointe_percee'),
    ),
    # relaxed, a word that is a stop word in some language ("will") is not
    # "any document" (the strict query still reads it as "mont...")
    Case(
        'will mont',
        'w',
        'search review 2026-12',
        absent=('buet', 'cogne', 'olan', 'galibier'),
    ),
    # the unrelated strict hit stays first, the good one is added after it
    Case(
        'Mont Buet',
        'r',
        'search review 2026-12',
        first='buet_tours',
        found=('buet_route', 'buet_tours'),
    ),
    Case('Buet', 'w', 'search review 2026-12', first='buet', absent=('oreb',)),
    Case('Mont Cervin', 'w', 'search review 2026-12', first='cervin'),
    Case('Pic Olan', 'w', 'search review 2026-12', first='olan', absent=('pic_lan',)),
    Case(
        'Pointe du Grépon',
        'w',
        'search review 2026-12',
        first='grepon',
        absent=('pointe_percee',),
    ),
    Case(
        'cabane Albert 1er',
        'w',
        'search review 2026-12',
        first='refuge_albert',
        absent=('pointe_albert', 'lac_1er_mai'),
    ),
    # C: typos in several words, and the adjectives still tell the documents apart
    Case(
        'grand veimont',
        'w',
        'search review 2026-12',
        first='veymont',
        absent=('petit_veymont', 'grand_combin'),
    ),
    Case(
        'grand conbin',
        'w',
        'search review 2026-12',
        found=('combin',),
        absent=('veymont',),
    ),
    Case('pierra mentha', 'w', 'search review 2026-12', first='pierra_menta'),
    Case('pierra mentha', 'r', 'search review 2026-12', found=('pierre_menta_route',)),
    # C: NOT relaxed, the strict search finds what is asked
    Case(
        'Refuge Albert 1er',
        'w',
        'search review 2026-12',
        first='refuge_albert',
        absent=('pointe_albert', 'lac_1er_mai'),
    ),
    Case(
        'Pointe Percée',
        'w',
        'search review 2026-12',
        first='pointe_percee',
        absent=('cascade_percee',),
    ),
    Case(
        'Tour Verte',
        'w',
        'search review 2026-12',
        first='tour_verte',
        absent=('aiguille_verte', 'montagne_verte'),
    ),
    # D: the quality breaks the ties of the titles
    Case(
        'Verte',
        'w',
        'search review 2026-12',
        first='aiguille_verte_fine',
        found=('montagne_verte', 'tour_verte'),
    ),
    Case('Everest', 'r', 'search review 2026-12', first='everest'),
    # [search index 2026-12] A: the abbreviations of the titles, both ways
    Case('mt blanc', 'w', 'search index 2026-12', first='mb_wp'),
    Case('mt blanc', 'r', 'search index 2026-12', found=('mb_normale',)),
    Case('ste victoire', 'w', 'search index 2026-12', first='ste_victoire'),
    Case('sainte victoire', 'w', 'search index 2026-12', first='ste_victoire'),
    Case('aiguille du midi', 'r', 'search index 2026-12', found=('aig_midi_route',)),
    Case('ag du midi', 'w', 'search index 2026-12', first='aiguille_midi'),
    Case('ref albert 1er', 'w', 'search index 2026-12', found=('refuge_albert',)),
    # "st" typed on its way to a word that starts with it
    Case('st', 'w', 'search index 2026-12', found=('stelvio', 'st_jean')),
    Case('stel', 'w', 'search index 2026-12', first='stelvio'),
    # the abbreviations are not expanded in the prefixes: "saint" is not "st"
    Case(
        'saint',
        'w',
        'search index 2026-12',
        found=('st_jean',),
        absent=('stelvio',),
    ),
    # the orientations, in full or abbreviated, in the title or in the query
    Case(
        'eiger face nord',
        'r',
        'search index 2026-12',
        found=('eiger_nord', 'eiger_n'),
        absent=('eiger_sud',),
    ),
    Case('eiger face n', 'r', 'search index 2026-12', found=('eiger_nord', 'eiger_n')),
    Case('eiger face north', 'r', 'search index 2026-12', found=('eiger_nord',)),
    Case(
        'eiger arete nord est',
        'r',
        'search index 2026-12',
        found=('eiger_ne',),
        absent=('eiger_nord',),
    ),
    Case(
        'couloir nord ouest',
        'r',
        'search index 2026-12',
        found=('couloir_nw', 'couloir_nord_ouest'),
        absent=('couloir_est',),
    ),
    Case('couloir nw', 'r', 'search index 2026-12', found=('couloir_nord_ouest',)),
    Case('couloir ouest', 'r', 'search index 2026-12', found=('couloir_o',)),
    Case('couloir est', 'r', 'search index 2026-12', found=('couloir_est',)),
    # "est" and "o" are orientations in the raw fields only: no stop word effect,
    # and a letter typed last neither empties nor floods the results
    Case("dent de l'est", 'w', 'search index 2026-12', first='dent_est'),
    Case('mont e', 'w', 'search index 2026-12', found=('mont_est', 'mb_wp')),
    Case('mont o', 'w', 'search index 2026-12', found=('mb_wp',)),
    # B: the activity and the area, beyond the title (the fallback of the strict
    # search)
    Case(
        'meije ski',
        'r',
        'search index 2026-12',
        found=('meije_ski',),
        absent=('meije_climb',),
    ),
    Case(
        'buet raquettes',
        'r',
        'search index 2026-12',
        first='buet_raquettes',
        absent=('buet_route',),
    ),
    Case(
        'via ferrata vercors',
        'r',
        'search index 2026-12',
        found=('vf_vercors',),
        absent=('vf_vanoise', 'climb_vercors'),
    ),
    Case(
        'refuge vanoise',
        'w',
        'search index 2026-12',
        found=('hut_vanoise',),
        absent=('summit_vanoise',),
    ),
    Case('ski vercors', 'r', 'search index 2026-12', found=('ski_vercors',)),
    # "col" is a stop word of some languages: it must not match every document
    Case(
        'col ski vercors',
        'r',
        'search index 2026-12',
        absent=('ski_vercors', 'climb_vercors', 'vf_vercors'),
    ),
    # an area alone is not a title: the documents of the range stay out
    Case(
        'vercors',
        'w',
        'search index 2026-12',
        absent=('summit_vercors',),
    ),
    Case(
        'vercors',
        'r',
        'search index 2026-12',
        absent=('vf_vercors', 'climb_vercors'),
    ),
    Case('Mont Blanc', 'w', 'search index 2026-12', first='mb_wp', absent=('gouter',)),
    # the type of a route and its area, beyond the title: the words all found
    # there, the typos are not tolerated ("corse" is not "Corne")
    Case(
        'Traversée de la Corse',
        'r',
        '342561',
        found=('hr_corse', 'bavella_traverse'),
        absent=('corne_traverse', 'col_corne_traverse'),
    ),
    Case(
        'traversee corse',
        'r',
        '342561',
        found=('hr_corse', 'bavella_traverse'),
        absent=('corne_traverse', 'col_corne_traverse'),
    ),
    Case('raid corse', 'r', '342561', first='hr_corse', absent=('corde_raide',)),
    Case(
        'boucle vercors',
        'r',
        '342561',
        found=('loop_vercors',),
        absent=('climb_vercors', 'vf_vercors'),
    ),
    # the author of a book, the code of a map
    Case('Volodia Shahshahani', 'b', 'search index 2026-12', found=('volodia',)),
    Case('3333 OT', 'm', 'search index 2026-12', found=('map_3333',)),
    # C: the text of the articles, after the title
    Case(
        'nivologie',
        'c',
        'search index 2026-12',
        first='article_title',
        found=('article_snow',),
        absent=('article_other',),
    ),
    Case(
        'réchappe',
        'c',
        'search index 2026-12',
        found=('article_rechappe',),
        absent=('article_other', 'article_snow'),
    ),
    # the address of a link is not text
    Case('avalanche', 'c', 'search index 2026-12', absent=('article_snow',)),
    # D: the popularity breaks the ties of the titles
    Case(
        'gran sasso',
        'r',
        'search index 2026-12',
        first='sasso_popular',
        found=('sasso_unpopular',),
    ),
    Case(
        'gran sasso',
        'w',
        'search index 2026-12',
        first='gran_sasso',
        found=('gran_sasso_decoy',),
    ),
]


def _make(doc):
    quality = {'quality': doc.quality} if doc.quality else {}
    if doc.type == 'a':
        return Area(
            **quality,
            **doc.fields,
            locales=[
                DocumentLocale(lang=lang, title=title)
                for lang, title in doc.titles.items()
            ],
        )
    if doc.type == 'b':
        return Book(
            **quality,
            **doc.fields,
            locales=[
                DocumentLocale(lang=lang, title=title)
                for lang, title in doc.titles.items()
            ],
        )
    if doc.type == 'm':
        return TopoMap(
            **quality,
            editor='IGN',
            scale='25000',
            **doc.fields,
            locales=[
                DocumentLocale(lang=lang, title=title)
                for lang, title in doc.titles.items()
            ],
        )
    if doc.type == 'c':
        return Article(
            **quality,
            categories=['site_info'],
            article_type='collab',
            locales=[
                DocumentLocale(
                    lang=lang,
                    title=title,
                    summary=doc.fields['summary'],
                    description=doc.fields['description'],
                )
                for lang, title in doc.titles.items()
            ],
        )
    if doc.type == 'w':
        return Waypoint(
            **{'waypoint_type': 'summit', **doc.fields},
            **quality,
            elevation=2000,
            geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
            locales=[
                WaypointLocale(lang=lang, title=title)
                for lang, title in doc.titles.items()
            ],
        )
    return Route(
        **quality,
        **doc.fields,
        elevation_max=3000,
        elevation_min=2000,
        locales=[
            RouteLocale(lang=lang, title_prefix=prefix, title=title)
            for lang, (prefix, title) in doc.titles.items()
        ],
    )


def _associate(session, documents):
    """Link the documents of the corpus: their areas, the routes of the waypoints
    and the outings of the routes.
    """
    links = []
    for key, doc in CORPUS.items():
        document = documents[key]
        links += [
            AreaAssociation(
                document_id=document.document_id,
                area_id=documents[area].document_id,
            )
            for area in doc.areas
        ]
        links += [
            Association.create(document, documents[route]) for route in doc.routes
        ]
        for _ in range(doc.outings):
            outing = Outing(
                activities=['hiking'],
                date_start=datetime.date(2026, 1, 1),
                date_end=datetime.date(2026, 1, 1),
                locales=[OutingLocale(lang='fr', title='Sortie')],
            )
            session.add(outing)
            session.flush()
            links.append(Association.create(document, outing))
    session.add_all(links)
    session.flush()


# The corpus is built and indexed once for all the cases of this module, not
# once per case (~4 s each): the cases only search, they never write. It lives
# in a transaction of its own, rolled back after the last case; each case runs
# in a SAVEPOINT of it, so that a write would still be undone after the case.


@pytest.fixture(scope='module')
def corpus_db(test_database, db_engine, module_navitia_mocked):
    """Index the corpus alone, in a transaction kept for the whole module.

    Return the connection and the document id of each key.
    """
    from c2corg_api.models import sessionmaker

    connection = db_engine.connect()
    trans = connection.begin()
    session = sessionmaker()(bind=connection)
    documents = {key: _make(doc) for key, doc in CORPUS.items()}
    session.add_all(documents.values())
    session.flush()
    _associate(session, documents)
    # a new index: the documents of the previous tests are rolled back in the
    # database but stay in the index, and would push the corpus out of the
    # results
    reset_search_index(session)
    ids = {key: doc.document_id for key, doc in documents.items()}
    session.close()
    yield connection, ids
    trans.rollback()
    connection.close()


@pytest.fixture
def db_connection(corpus_db):
    """The connection of the corpus, in a SAVEPOINT rolled back after the case.

    Replaces the fixture of conftest.py for this module: `client` and the views
    then see the corpus.
    """
    from c2corg_api.models import DBSession

    connection, _ = corpus_db
    savepoint = connection.begin_nested()
    DBSession.configure(bind=connection, join_transaction_mode='create_savepoint')
    yield connection
    if savepoint.is_active:
        savepoint.rollback()
    DBSession.remove()


@pytest.fixture
def corpus(corpus_db):
    """The document id of each key of the corpus."""
    return corpus_db[1]


_RESULT_KEYS = {
    'w': 'waypoints',
    'r': 'routes',
    'b': 'books',
    'c': 'articles',
    'm': 'maps',
}


def _search(client, query, type_):
    params = urlencode({'q': query, 't': type_, 'pl': 'fr', 'limit': LIMIT})
    response = client.get(f'/search?{params}', status=200)
    return [
        doc['document_id'] for doc in response.json[_RESULT_KEYS[type_]]['documents']
    ]


def _case_id(case):
    return f'{case.source}-{case.type}-{case.query}'


def _params():
    for case in CASES:
        marks = (
            [pytest.mark.xfail(reason=case.missing, strict=True)]
            if case.missing
            else []
        )
        yield pytest.param(case, marks=marks, id=_case_id(case))


@pytest.mark.parametrize('case', list(_params()))
def test_relevance(client, corpus, case):
    ids = _search(client, case.query, case.type)
    key_of = {v: k for k, v in corpus.items()}
    got = [key_of.get(i, i) for i in ids]

    if case.first:
        assert got[:1] == [case.first], f'{case.query!r} -> {got}'
    for key in case.found:
        assert key in got, f'{case.query!r} -> {got}, {key} missing'
    for key in case.absent:
        assert key not in got, f'{case.query!r} -> {got}, {key} found'
