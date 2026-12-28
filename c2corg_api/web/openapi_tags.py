"""The tags of the operations of the OpenAPI document, in their order."""
# Each route names its tag when it is added (`tags=[...]` of add_api_route,
# `tag` of web.documents.include_handler_write): one of these. TAGS lists them
# all, in the order Swagger UI and ReDoc show them, with their description
# (the top-level `tags` of the document, web.openapi). A tag used by no
# operation, or an operation with a tag not listed, fails the tests
# (test_openapi.py).

DOCUMENTS = 'Documents'
WAYPOINTS = 'Waypoints'
ROUTES = 'Routes'
OUTINGS = 'Outings'
XREPORTS = 'Incident reports'
IMAGES = 'Images'
AREAS = 'Areas'
MAPS = 'Maps'
ARTICLES = 'Articles'
BOOKS = 'Books'
ASSOCIATIONS_AND_HISTORY = 'Associations and history'
MAP_LAYERS = 'Map layers'
PUBLIC_TRANSPORT = 'Public transport'
AVALANCHE_BULLETINS = 'Avalanche bulletins'
WEATHER_STATIONS = 'Weather stations'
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
        'name': WAYPOINTS,
        'description': 'The waypoints: summits, huts, parkings, climbing sites...',
    },
    {
        'name': ROUTES,
        'description': 'The routes that climb the waypoints, and the routes a '
        'track followed.',
    },
    {
        'name': OUTINGS,
        'description': 'The outings the users did on the routes.',
    },
    {
        'name': XREPORTS,
        'description': 'The reports of the accidents and incidents of the users.',
    },
    {
        'name': IMAGES,
        'description': 'The images, their upload and their files.',
    },
    {
        'name': AREAS,
        'description': 'The areas (countries, ranges, administrative '
        'divisions) that cover the documents.',
    },
    {
        'name': MAPS,
        'description': 'The topographic maps that cover the documents.',
    },
    {
        'name': ARTICLES,
        'description': 'The articles of the users.',
    },
    {
        'name': BOOKS,
        'description': 'The books of the guidebook.',
    },
    {
        'name': ASSOCIATIONS_AND_HISTORY,
        'description': 'The associations between documents, and the history '
        'of the changes of the documents and of their associations.',
    },
    {
        'name': MAP_LAYERS,
        'description': 'The heatmaps, tracks and peaks a map shows for the '
        'documents in a box, and the tiles of the airspaces.',
    },
    {
        'name': PUBLIC_TRANSPORT,
        'description': 'The stop areas near the waypoints, and the journeys '
        'and reachable documents of public transport (Navitia).',
    },
    {
        'name': AVALANCHE_BULLETINS,
        'description': 'The avalanche regions, their danger and snow by day, '
        'and the bulletins of their official services.',
    },
    {
        'name': WEATHER_STATIONS,
        'description': 'The mountain weather stations: their snow depth, '
        'temperature, wind and precipitation.',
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
        'of the texts, the internal links to add, and the orphan, broken or '
        'duplicate images.',
    },
    {
        'name': SERVICE,
        'description': 'The health of the API and the sitemaps of the site.',
    },
]
