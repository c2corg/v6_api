"""The examples of the OpenAPI document: request bodies and query parameters."""
# Swagger UI fills "Try it out" with them, and ReDoc shows them next to the
# schemas (#2878). They tell one story on camptocamp.org data: a summit (the
# Mont Blanc du Tacul), a route on it, an outing of that route, an image and
# an article. The bodies are OpenAPI `examples` of the request body (a name ->
# {summary, value}), set as `body_examples` on the write's endpoint
# (web.documents.include_handler_write) and added by web.openapi.request_bodies;
# the parameters are `openapi_examples` of their Query, or `examples` of the
# search filters (web.search_parameters).
#
# test_openapi_examples.py checks every example against the schema it
# illustrates, and sends the bodies and the queries to the API: an example
# must stay a request the API accepts. To add one: a body to `body_examples`
# of the write's handler (or to the document types here), a parameter to
# QUERY or FILTERS; the test then checks it.
# Geometries are GeoJSON strings in EPSG:3857, as the API reads them. No real
# account: the password and the captcha are placeholders.

import copy

# the documents of the examples: the ids of camptocamp.org where they exist
# (the summit, the Mont-Blanc range), else made-up ones
SUMMIT_ID = 37582
ROUTE_ID = 1852734
OUTING_ID = 1852790
IMAGE_ID = 1852791
ARTICLE_ID = 1852792
BOOK_ID = 1852793
XREPORT_ID = 1852794
# the user sending the request (its profile has the id of the user)
USER_ID = 123456
OTHER_USER_ID = 234567
MONT_BLANC_RANGE_ID = 14410

# a placeholder, not a real password (12 characters at least, with a
# lowercase and an uppercase letter, a digit and a sign)
PASSWORD = 'Example-passw0rd'  # nosec B105 (not a secret)
# the reCAPTCHA token the UI gets from Google
CAPTCHA = 'the-recaptcha-token-of-the-ui'  # nosec B105 (not a secret)

_SUMMIT_GEOM = '{"type": "Point", "coordinates": [766764, 5757389]}'
# from the Cosmiques hut, by the col du Midi and the shoulder
_ROUTE_GEOM_DETAIL = (
    '{"type": "LineString", "coordinates": [[766691, 5759893], '
    '[767047, 5759381], [766880, 5758262], [766764, 5757389]]}'
)
_IMAGE_GEOM = '{"type": "Point", "coordinates": [767047, 5759381]}'

LOGIN = {
    'login': {
        'summary': 'Log in',
        'description': 'Answers a token for the `Authorization` header '
        '(`JWT token="<token>"`).',
        'value': {'username': 'alice', 'password': PASSWORD, 'remember': True},
    }
}

REGISTER = {
    'register': {
        'summary': 'Create an account',
        'description': 'The account is used once its email is validated (the '
        'link of the email sent).',
        'value': {
            'username': 'alice',
            'forum_username': 'alice',
            'name': 'Alice',
            'email': 'alice@example.com',
            'lang': 'en',
            'password': PASSWORD,
            'captcha': CAPTCHA,
        },
    }
}

ASSOCIATION = {
    'image_of_outing': {
        'summary': 'An image of an outing',
        'description': 'The two documents: the parent, then the child, in the '
        'order of their types (a waypoint before its routes, a route or an '
        'outing before its images...). A user may remove an association '
        'only with one of their outings, of their personal images or '
        'articles, or of an incident report they created or are associated '
        'with; a moderator, any. None removes an association a document needs '
        '(400): the main or the last waypoint of a route, the last route or '
        'user of an outing, the last document of an image (a moderator may, '
        'with `?allow_orphan=true`: the image is then orphan).',
        'value': {'parent_document_id': OUTING_ID, 'child_document_id': IMAGE_ID},
    }
}

FOLLOW = {
    'follow': {
        'summary': 'A user',
        'value': {'user_id': OTHER_USER_ID},
    }
}

_CREATIONS = {
    'waypoints': (
        'A summit',
        {
            'waypoint_type': 'summit',
            'elevation': 4248,
            'prominence': 157,
            'quality': 'medium',
            'geometry': {'geom': _SUMMIT_GEOM},
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Mont Blanc du Tacul',
                    'summary': 'Le premier sommet de la traversée des trois '
                    'monts, au-dessus du col du Midi.',
                    'description': "Accès par le téléphérique de l'Aiguille du Midi.",
                }
            ],
        },
    ),
    'routes': (
        'A route on a summit',
        {
            'main_waypoint_id': SUMMIT_ID,
            'activities': ['snow_ice_mixed'],
            'elevation_min': 3532,
            'elevation_max': 4248,
            'height_diff_up': 800,
            'height_diff_difficulties': 600,
            'durations': ['1'],
            'orientations': ['N', 'NW'],
            'global_rating': 'PD',
            'glacier_gear': 'glacier_crampons',
            'configuration': ['face'],
            'route_types': ['return_same_way'],
            'quality': 'medium',
            'geometry': {'geom_detail': _ROUTE_GEOM_DETAIL},
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Voie normale par la face N',
                    'summary': 'Une course glaciaire classique, exposée aux séracs.',
                    'gear': 'Matériel de glacier, piolet, crampons.',
                }
            ],
            'associations': {'waypoints': [{'document_id': SUMMIT_ID}]},
        },
    ),
    'outings': (
        'An outing of a route',
        {
            'activities': ['snow_ice_mixed'],
            'date_start': '2025-07-12',
            'date_end': '2025-07-12',
            'elevation_max': 4248,
            'height_diff_up': 800,
            'condition_rating': 'good',
            'glacier_rating': 'easy',
            'public_transport': True,
            'quality': 'medium',
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Mont Blanc du Tacul : voie normale',
                    'conditions': 'Bonne trace, regel correct, sommet à 8 h.',
                }
            ],
            'associations': {
                'routes': [{'document_id': ROUTE_ID}],
                'users': [{'document_id': USER_ID}],
            },
        },
    ),
    'images': (
        'An image of a summit and of its route',
        {
            'filename': '1783929600_1234567890.jpg',
            'image_type': 'collaborative',
            'activities': ['snow_ice_mixed'],
            'categories': ['landscapes'],
            'elevation': 3532,
            'width': 4000,
            'height': 3000,
            'geometry': {'geom': _IMAGE_GEOM},
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Le Mont Blanc du Tacul depuis le col du Midi',
                }
            ],
            'associations': {
                'waypoints': [{'document_id': SUMMIT_ID}],
                'routes': [{'document_id': ROUTE_ID}],
            },
        },
    ),
    'articles': (
        'A collaborative article',
        {
            'article_type': 'collab',
            'categories': ['technical'],
            'activities': ['snow_ice_mixed', 'skitouring'],
            'quality': 'medium',
            'locales': [
                {
                    'lang': 'en',
                    'title': 'Crevasse rescue',
                    'summary': 'Hauling a partner out of a crevasse.',
                    'description': '## The anchor\n\nBury an ice axe...',
                }
            ],
        },
    ),
    'books': (
        'A guidebook',
        {
            'book_types': ['topo'],
            'activities': ['snow_ice_mixed', 'mountain_climbing'],
            'author': 'A. Guide',
            'editor': 'Example Editions',
            'nb_pages': 320,
            'publication_date': '2020',
            'langs': ['fr'],
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Le massif du Mont-Blanc : 100 courses classiques',
                }
            ],
            'associations': {'waypoints': [{'document_id': SUMMIT_ID}]},
        },
    ),
    'xreports': (
        'An incident report',
        {
            'date': '2025-07-12',
            'event_type': 'crevasse_fall',
            'event_activity': 'snow_ice_mixed',
            'nb_participants': 2,
            'nb_impacted': 1,
            'rescue': False,
            'severity': 'severity_no',
            'elevation': 3700,
            'geometry': {'geom': _IMAGE_GEOM},
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Chute en crevasse sous le Tacul',
                    'description': 'Pont de neige rompu à la descente.',
                }
            ],
            'associations': {'routes': [{'document_id': ROUTE_ID}]},
        },
    ),
}

# the id each document of the examples has, once created
IDS = {
    'waypoints': SUMMIT_ID,
    'routes': ROUTE_ID,
    'outings': OUTING_ID,
    'images': IMAGE_ID,
    'articles': ARTICLE_ID,
    'books': BOOK_ID,
    'xreports': XREPORT_ID,
}

# the locale an update adds: its language and title
_ADDED_LOCALES = {
    'waypoints': ('en', 'Mont Blanc du Tacul'),
    'routes': ('en', 'Normal route by the N face'),
    'outings': ('en', 'Mont Blanc du Tacul: normal route'),
    'images': ('en', 'The Mont Blanc du Tacul from the col du Midi'),
    'articles': ('fr', 'Sauvetage en crevasse'),
    'books': ('en', 'The Mont Blanc range: 100 classic climbs'),
    'xreports': ('en', 'Crevasse fall below the Tacul'),
}
_LANGUAGES = {'en': 'English', 'fr': 'French'}


def document_creation(prefix):
    """Return the examples of the body creating a document of a type, or None."""
    if prefix not in _CREATIONS:
        return None
    summary, value = _CREATIONS[prefix]
    return {
        'create': {
            'summary': summary,
            'description': 'Answers the id of the new document (`document_id`).',
            'value': copy.deepcopy(value),
        }
    }


def document_update(prefix):
    """Return the examples of the body updating a document of a type, or None."""
    if prefix not in _CREATIONS:
        return None
    lang, _ = _ADDED_LOCALES[prefix]
    return {
        'update': {
            'summary': 'Add a locale, with the versions read',
            'description': 'The document as read (`GET` with `e=1`), changed '
            'and sent back whole, with its `version` and those of its locales '
            'and of its geometry: a version that is no longer the last one '
            'answers 409 (someone else saved first). A new locale has no '
            'version. `message` is the comment of the change, shown in the '
            'history.',
            'value': {
                'message': f'Add the {_LANGUAGES[lang]} title',
                'document': _updated_document(prefix),
            },
        }
    }


def _updated_document(prefix):
    """Return the document of the example of a type, as read, then changed."""
    document = copy.deepcopy(_CREATIONS[prefix][1])
    document['document_id'] = IDS[prefix]
    document['version'] = 1
    for locale in document['locales']:
        locale['version'] = 1
    if 'geometry' in document:
        document['geometry']['version'] = 1
    lang, title = _ADDED_LOCALES[prefix]
    document['locales'].append({'lang': lang, 'title': title})
    return document


def _example(summary, value):
    return {'summary': summary, 'value': value}


# the parameters of the listings (GET /{type}) and of GET /search
QUERY = {
    'q': {
        'waypoints': _example('A word of the title', 'tacul'),
        'routes': _example('A word of the title', 'tacul'),
        'outings': _example('A word of the title', 'tacul'),
        'images': _example('A word of the title', 'tacul'),
        'articles': _example('A word of the title', 'crevasse'),
        'books': _example('A word of the title', 'mont-blanc'),
        'search': _example('A word', 'tacul'),
    },
    'pl': _example('French first', 'fr'),
    # the Mont-Blanc range, around Chamonix
    'bbox': _example('Around Chamonix (EPSG:3857)', '750000,5740000,790000,5775000'),
    'limit': _example('Ten documents', 10),
    'offset': _example('From the first', 0),
    't': _example('Waypoints and routes', 'w,r'),
}
# the types whose documents have a place: a box finds them
LOCATED = ('waypoints', 'routes', 'outings', 'images', 'xreports')


def query_examples(name, prefix=None):
    """Return the `openapi_examples` of a query parameter, or None."""
    example = QUERY.get(name)
    if example is None:
        return None
    if name == 'bbox' and prefix is not None and prefix not in LOCATED:
        # a listing of documents without a place: a box finds nothing
        return None
    if 'value' not in example:
        example = example.get(prefix)
        if example is None:
            return None
    return {name: copy.deepcopy(example)}


# the search filters (web.search_parameters), by document type and filter
FILTERS = {
    'w': {'wtyp': _example('The summits', ['summit'])},
    'r': {
        'act': _example('Snow, ice and mixed', ['snow_ice_mixed']),
        'a': _example('In the Mont-Blanc range', [MONT_BLANC_RANGE_ID]),
    },
    'o': {
        'act': _example('Snow, ice and mixed', ['snow_ice_mixed']),
        'a': _example('In the Mont-Blanc range', [MONT_BLANC_RANGE_ID]),
        'date': _example('In July 2025', '2025-07-01,2025-07-31'),
    },
    'i': {'act': _example('Snow, ice and mixed', ['snow_ice_mixed'])},
    'c': {'act': _example('Snow, ice and mixed', ['snow_ice_mixed'])},
}


def filter_examples(doc_type, name):
    """Return the `examples` of a search filter of a document type, or None."""
    example = FILTERS.get(doc_type, {}).get(name)
    return None if example is None else {name: copy.deepcopy(example)}
