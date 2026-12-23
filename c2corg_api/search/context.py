"""What a document is about, beyond its title: the `context` fields of the index.

"meije ski" must find the ski routes of La Meije although no title says "ski",
and "via ferrata vercors" the via ferratas of the Vercors although their titles
name neither. Two fields hold it (see `get_context`):

- `context_kind`: the words that say what the document is (its type, its
  activities, the types of a route), in the languages of the site, see
  `KIND_WORDS`;
- `context`: where it is (the titles of its areas, in all the languages), and for
  the books and the maps what identifies them (author, editor, ISBN, code).

They are searched in the fallback of the text search only (`_context_query` in
search/__init__.py), never in the strict query: "Mont Blanc" would match every
document of the Mont-Blanc range.
"""

from c2corg_api.models.book import BOOK_TYPE
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.topo_map import MAP_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE

# The words of the values of the enums that tell what a document is, in fr, en, it,
# de, es (and ca for the activities). The analyzers fold the accents and the case,
# and the plural is not stemmed here: both forms are listed. Values without words
# are not listed.
KIND_WORDS = {
    # the activities
    'skitouring': 'ski randonnée rando skitour skitouring ski-touring sci alpinismo '
    'skialpinismus skitouren esquí montaña esqui muntanya',
    'snow_ice_mixed': 'neige glace mixte snow ice mixed neve ghiaccio misto schnee eis',
    'mountain_climbing': 'alpinisme alpinism mountaineering alpinismus bergsteigen '
    'montañismo',
    'rock_climbing': 'escalade rocher rock climbing arrampicata klettern escalada '
    'grimpe',
    'ice_climbing': 'cascade glace ice climbing cascata ghiaccio eisklettern '
    'escalada hielo',
    'hiking': 'randonnée rando pédestre hiking walking escursionismo wandern '
    'senderismo marche',
    'snowshoeing': 'raquette raquettes snowshoe snowshoes snowshoeing racchette '
    'schneeschuh schneeschuhwandern raquetas',
    'paragliding': 'parapente paragliding parapendio gleitschirm gleitschirmfliegen '
    'parapente',
    'mountain_biking': 'vtt vélo bike biking mountainbike mountain-bike mtb bici '
    'mountainbiken',
    'via_ferrata': 'via ferrata klettersteig vía',
    'slacklining': 'slackline highline slacklining',
    # the types of the waypoints
    'summit': 'sommet sommets summit peak cima vetta gipfel cumbre',
    'pass': 'col cols pass passo joch paso',  # nosec B105 (a waypoint type)
    'lake': 'lac lacs lake lago see',
    'waterfall': 'cascade cascades waterfall cascata wasserfall catarata',
    'locality': 'lieu-dit lieu dit locality località localita ort',
    'bisse': 'bisse bisses',
    'canyon': 'canyon canyoning torrentisme canyoning',
    'access': 'accès acces access parking accesso zugang acceso',
    'climbing_outdoor': 'site escalade falaise falaises crag crags climbing '
    'arrampicata klettergarten escalada',
    'climbing_indoor': 'salle escalade sae indoor gym palestra kletterhalle',
    'hut': 'refuge refuges cabane cabanes hut huts rifugio rifugi hütte hutte refugio',
    'gite': 'gîte gite gites',
    'shelter': 'abri abris shelter ricovero unterstand refugio',
    'bivouac': 'bivouac bivouacs bivacco biwak vivac',
    'camp_site': 'camping campsite camp site',
    'base_camp': 'camp base basecamp',
    'local_product': 'produit produits local product products prodotti',
    'paragliding_takeoff': 'décollage decollage parapente takeoff launch',
    'paragliding_landing': 'atterrissage attero parapente landing',
    'cave': 'grotte grottes cave caves speleologie spéléo grotta höhle cueva',
    'waterpoint': 'point eau source water spring sorgente quelle fuente',
    'weather_station': 'station météo meteo weather stazione wetterstation',
    'webcam': 'webcam',
    'slackline_spot': 'slackline highline spot',
    # the types of climbing sites (`climbing_outdoor_types`, `climbing_outdoor_type`)
    'single': 'couenne single pitch',
    'multi': 'grande voie multi pitch multipitch',
    'bloc': 'bloc blocs bouldering boulder',
    'psicobloc': 'psicobloc deep water solo',
    # the types of the routes (`route_types`): "traversée corse" finds the
    # traverses of Corsica, whose titles seldom say "traversée". Not "tour", which
    # is also a summit ("Tour Ronde"): the "Tour du..." are found by their title
    'return_same_way': 'aller-retour aller retour andata ritorno hin zurück ida vuelta',
    'loop': 'boucle boucles loop loops anello rundtour rundweg circular',
    'loop_hut': 'boucle boucles loop loops anello rundtour rundweg circular',
    'traverse': 'traversée traversées traverse traverses traversata traversate '
    'überschreitung travesía travessa',
    'raid': 'raid raids itinérance trek trekking',
    'expedition': 'expédition expéditions expedition expeditions spedizione expedición',
}


def _kind_words(values):
    """Return the words of the values of an enum (a value or a list of values)."""
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    return [KIND_WORDS[value] for value in values if value in KIND_WORDS]


def _area_titles(document):
    """Return the titles of the areas of the document, in all the languages."""
    titles = []
    for area in document._areas:
        for locale in area.locales:
            if locale.title not in titles:
                titles.append(locale.title)
    return titles


def get_context(document):
    """Return `(context, context_kind)` of a document, as texts (empty if none).

    The areas of the document must be loaded with their locales (`sync.get_documents`).
    """
    if document.type in (WAYPOINT_TYPE, ROUTE_TYPE, OUTING_TYPE):
        kind = _kind_words(getattr(document, 'activities', None))
        kind += _kind_words(getattr(document, 'waypoint_type', None))
        kind += _kind_words(getattr(document, 'climbing_outdoor_types', None))
        kind += _kind_words(getattr(document, 'climbing_outdoor_type', None))
        kind += _kind_words(getattr(document, 'route_types', None))
        return ' '.join(_area_titles(document)), ' '.join(kind)
    # what identifies them is the context and also what they are: a search of
    # the author alone is the only one that finds them
    if document.type == BOOK_TYPE:
        identity = [document.author, document.editor, document.isbn]
    elif document.type == MAP_TYPE:
        identity = [document.code, document.editor]
    else:
        return '', ''
    identity = ' '.join(str(value) for value in identity if value)
    return identity, identity
