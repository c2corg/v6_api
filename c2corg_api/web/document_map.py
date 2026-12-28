"""The map overlays of outings and routes, and the peaks of a panorama."""
# The routes call the functions of views/document_map.py through
# web.handlers, as the other read routes do. The search filters of the
# documents listing (act, date, r, w, a, ...) are read from the query by the
# view: they are described in the OpenAPI document, not declared one by one.

from typing import Annotated

from fastapi import Depends, Query, Request

from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.views.document_map import (
    read_outings_heatmap,
    read_outings_tracks,
    read_routes_heatmap,
    read_routes_tracks,
    read_waypoints_peaks,
    validate_ids,
    validate_recent,
    validate_tracks_overlay_enabled,
)
from c2corg_api.views.validation import (
    validate_bbox,
    validate_preferred_lang_param,
)
from c2corg_api.web import examples
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.handlers import serve_read
from c2corg_api.web.params import Lang, described
from c2corg_api.web.responses.maps import Heatmap, MapTracks, Peaks
from c2corg_api.web.search_parameters import search_filter_parameters

User = Annotated[CurrentUser | None, Depends(current_user)]
# checked by the validators of views/validation.py
Bbox = Annotated[
    described({'type': 'string'}),
    Query(
        description='The box: `xmin,ymin,xmax,ymax`, in EPSG:3857.',
        openapi_examples=examples.query_examples('bbox'),
    ),
]
PreferredLang = Annotated[
    Lang | None,
    Query(
        alias='pl',
        description='The locale of each document in this language if it exists, '
        'else in the best other one.',
        openapi_examples=examples.query_examples('pl'),
    ),
]

# checked by `validate_recent`, like the box
Recent = Annotated[
    described({'type': 'integer', 'minimum': 1, 'maximum': 100}),
    Query(
        description='Instead of an empty answer when the box has too many tracks, '
        'the most recent ones (this many at most), and `truncated` tells that '
        'there are more. For the click on a place too busy to draw its tracks.'
    ),
]

# read by the view (`wants_partners`), like the box
Partners = Annotated[
    described({'type': 'boolean'}),
    Query(
        description='`1`: add the tracks of the partner outings (skitour, gulliver) '
        'that cross the box, after those of c2c: they have no `document_id` but '
        'an `id`, a `source` and a `url`. They fill what is left under the limit '
        'of tracks, and never make the answer `truncated`. Of the filters, only '
        '`act`, `date` and `a` apply to them: any other one is ignored. Ignored '
        'with `ids` and `recent`.'
    ),
]

FILTERS = 'The search filters of the documents listing apply as well.'


def include(app):
    """Add the routes of this module to the FastAPI application."""
    include_peaks(app)
    methods = ['GET', 'HEAD']
    for prefix, doc_type, heatmap, tracks in (
        ('outings', OUTING_TYPE, outings_heatmap, outings_tracks),
        ('routes', ROUTE_TYPE, routes_heatmap, routes_tracks),
    ):
        parameters = search_filter_parameters(doc_type)
        # described in the OpenAPI document (see web.openapi)
        heatmap.described = tracks.described = True
        app.add_api_route(
            f'/{prefix}/map/heatmap',
            heatmap,
            methods=methods,
            operation_id=heatmap.__name__,
            summary=f'Get the density of the {prefix} in a box',
            description='Buckets `{x, y, count}` (EPSG:3857) of a grid whose '
            f'cells depend on the size of the box, for a heatmap. {FILTERS}',
            tags=[tags.MAP_LAYERS],
            openapi_extra={'parameters': parameters},
        )
        app.add_api_route(
            f'/{prefix}/map/tracks',
            tracks,
            methods=methods,
            operation_id=tracks.__name__,
            summary=f'Get the tracks of the {prefix} in a box',
            description='The tracks (GeoJSON) of the documents crossing the box. '
            'With too many of them (100 by default) the answer is empty and '
            f'`truncated` is set. {FILTERS} `ids` restricts the answer to some '
            'documents.',
            tags=[tags.MAP_LAYERS],
            openapi_extra={'parameters': parameters},
        )


def include_peaks(app):
    """Add the route of the peaks of a panorama."""
    # described in the OpenAPI document (see web.openapi)
    waypoints_peaks.described = True
    app.add_api_route(
        '/waypoints/map/peaks',
        waypoints_peaks,
        methods=['GET', 'HEAD'],
        operation_id='waypoints_peaks',
        summary='Get the summits and passes in a box, for a panorama',
        description='The summits and the passes in a box, for the names of a '
        'panorama. Each peak is `[document_id, waypoint_type, elevation, lon, lat, '
        'title]` (EPSG:4326, the title in the language of `pl` if it exists). Above '
        '10000 peaks the answer is cut and `truncated` is set.',
        tags=[tags.MAP_LAYERS],
    )


def waypoints_peaks(
    request: Request, user: User, bbox: Bbox = None, lang: PreferredLang = None
):
    """Return the summits and the passes of a box."""
    return serve_read(
        request,
        user,
        [validate_bbox, validate_preferred_lang_param],
        read_waypoints_peaks,
    )


def outings_heatmap(request: Request, user: User, bbox: Bbox = None):
    """Return the density of the outings in a box."""
    return serve_read(
        request,
        user,
        [validate_tracks_overlay_enabled, validate_bbox, validate_ids],
        read_outings_heatmap,
    )


def outings_tracks(
    request: Request,
    user: User,
    bbox: Bbox = None,
    lang: PreferredLang = None,
    recent: Recent = None,
    partners: Partners = None,
):
    """Return the tracks of the outings in a box."""
    return serve_read(
        request,
        user,
        [
            validate_tracks_overlay_enabled,
            validate_bbox,
            validate_ids,
            validate_recent,
            validate_preferred_lang_param,
        ],
        read_outings_tracks,
    )


def routes_heatmap(request: Request, user: User, bbox: Bbox = None):
    """Return the density of the routes in a box."""
    return serve_read(
        request,
        user,
        [validate_tracks_overlay_enabled, validate_bbox, validate_ids],
        read_routes_heatmap,
    )


def routes_tracks(
    request: Request,
    user: User,
    bbox: Bbox = None,
    lang: PreferredLang = None,
    recent: Recent = None,
):
    """Return the tracks of the routes in a box."""
    return serve_read(
        request,
        user,
        [
            validate_tracks_overlay_enabled,
            validate_bbox,
            validate_ids,
            validate_recent,
            validate_preferred_lang_param,
        ],
        read_routes_tracks,
    )


# the answers, for the OpenAPI document (web.responses)
outings_heatmap.response_schema = routes_heatmap.response_schema = Heatmap
outings_tracks.response_schema = routes_tracks.response_schema = MapTracks
waypoints_peaks.response_schema = Peaks
