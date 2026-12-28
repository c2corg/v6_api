"""The answer of the image proxy (GET /images/proxy/{id}, views.image)."""

from c2corg_api.web.responses import RawAnswer

IMAGE_REDIRECT = RawAnswer(
    description='A redirect to the file of the image, on the server of the '
    'images: the file of the size and format asked, else the original one. A '
    'merged image redirects to the file of the image it was merged into.',
    status=302,
    headers={
        'Location': {
            'description': 'The URL of the file.',
            'schema': {'type': 'string', 'format': 'uri'},
        },
        'Cache-Control': {
            'description': 'Kept a day by the browsers and the proxies.',
            'schema': {'type': 'string'},
        },
    },
)
