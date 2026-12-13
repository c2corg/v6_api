"""The tags of the operations of the OpenAPI document, in their order."""
# Each route names its tag when it is added (`tags=[...]` of add_api_route,
# `tag` of web.documents.include_handler_write): one of these. TAGS lists them
# all, in the order Swagger UI and ReDoc show them, with their description
# (the top-level `tags` of the document, web.openapi). A tag used by no
# operation, or an operation with a tag not listed, fails the tests
# (test_openapi.py).

DOCUMENTS = 'Documents'
WAYPOINTS_AND_ROUTES = 'Waypoints and routes'
OUTINGS_AND_XREPORTS = 'Outings and incident reports'
IMAGES = 'Images'
AREAS_AND_MAPS = 'Areas and maps'
ARTICLES_AND_BOOKS = 'Articles and books'
ASSOCIATIONS_AND_HISTORY = 'Associations and history'
MAP_LAYERS = 'Map layers'
PUBLIC_TRANSPORT = 'Public transport'
AVALANCHE_BULLETINS = 'Avalanche bulletins'
PARTNER_SITES = 'Partner sites'
FEEDS = 'Feeds'
ACCOUNT = 'Account'
USERS = 'Users'
FAVOURITES = 'Favourites'
MODERATION = 'Moderation'
LINK_AND_IMAGE_CHECKS = 'Link and image checks'
SERVICE = 'Service'

TAGS = [
    {
        'name': DOCUMENTS,
        'description': 'Search the documents of all types, render their '
        'Markdown, link, comment and delete them.',
    },
    {
        'name': WAYPOINTS_AND_ROUTES,
        'description': 'The waypoints (summits, huts, parkings...) and the '
        'routes that climb them.',
    },
    {
        'name': OUTINGS_AND_XREPORTS,
        'description': 'The outings the users did on the routes, and the '
        'reports of their accidents and incidents.',
    },
    {
        'name': IMAGES,
        'description': 'The images, their upload and their files.',
    },
    {
        'name': AREAS_AND_MAPS,
        'description': 'The areas (countries, ranges...) and the topographic '
        'maps that cover the documents.',
    },
    {
        'name': ARTICLES_AND_BOOKS,
        'description': 'The articles of the users and the books of the guidebook.',
    },
    {
        'name': ASSOCIATIONS_AND_HISTORY,
        'description': 'The associations between documents, and the history '
        'of the changes of the documents and of their associations.',
    },
    {
        'name': MAP_LAYERS,
        'description': 'The heatmaps, tracks and peaks a map shows for the '
        'documents in a box.',
    },
    {
        'name': PUBLIC_TRANSPORT,
        'description': 'The stop areas near the waypoints, and the journeys '
        'and reachable documents of public transport (Navitia).',
    },
    {
        'name': AVALANCHE_BULLETINS,
        'description': 'The avalanche bulletins of the regions, from their '
        'official services.',
    },
    {
        'name': PARTNER_SITES,
        'description': 'The outings and routes of the partner sites, next to '
        'those of camptocamp.org.',
    },
    {
        'name': FEEDS,
        'description': 'The activity feeds: of the homepage, of the '
        'authenticated user, of a profile.',
    },
    {
        'name': ACCOUNT,
        'description': 'Register, log in, and manage the account and the '
        'preferences of the authenticated user.',
    },
    {
        'name': USERS,
        'description': 'The profiles of the users, and the users the '
        'authenticated user follows.',
    },
    {
        'name': FAVOURITES,
        'description': 'The favourite documents of the authenticated user and '
        'their folders.',
    },
    {
        'name': MODERATION,
        'description': 'For the moderators: merge, protect, revert, delete '
        'and restore documents; block users and remove accounts.',
    },
    {
        'name': LINK_AND_IMAGE_CHECKS,
        'description': 'For the moderators: the broken or suspicious links '
        'of the texts, and the orphan, broken or duplicate images.',
    },
    {
        'name': SERVICE,
        'description': 'The health of the API and the sitemaps of the site.',
    },
]
