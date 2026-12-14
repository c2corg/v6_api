"""The answers of the partner outings and routes (web.partner_outings)."""

import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel

Role = Literal['summit', 'start', 'end', 'hut']


class PartnerCredit(Inline):
    site: str
    site_url: str


class PartnerGeometry(Inline):
    geom: str = None
    quality: str = None


class PartnerAuthor(Inline):
    user_id: int = None
    name: str = None


class PartnerRating(Inline):
    ski_rating_min: str | None = None
    ski_rating_max: str | None = None
    raw: str | None = None
    system: str | None = None


class PartnerOutingWaypoint(Inline):
    document_id: int
    role: Role
    position: int = Field(description='The order among the places of the role.')


class PartnerArea(Inline):
    document_id: int = None
    area_type: str = None
    title: str = None


class PartnerRouteRef(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'A route, the same for both sides: `id` is `<source>:<id on the '
                'source>`, `c2c:<document_id>`. A partner route is no document: it '
                'is the copy each outing keeps of it (read the most recent outing '
                'of an `id` for its up-to-date title and link).'
            ),
        }
    )

    id: str
    source: str = Field(description='A source, or `c2c`.')
    url: str | None = Field(
        None,
        description='The route on the partner site (built from its id, or the '
        'one stored with the outing), `null` when the site has none we know, '
        'and for c2c.',
    )
    title: str


class PartnerMatch(Inline):
    """The c2c route a partner route is (`match` of a partner route and of an outing)."""

    document_id: int
    title: str | None = Field(None, description='The title of the c2c route, in `pl`.')
    score: float = Field(description='The similarity of the titles, 0.5 to 1.')


class PartnerOuting(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'An outing of a partner site, or of c2c (`source` `c2c`), shaped as '
                'a c2c outing where the fields are the same.'
            ),
        }
    )

    type: Literal['o'] = Field(description='An outing.')
    id: str = Field(description='`<source>:<id on the source>`, `c2c:<document_id>`.')
    source: str = Field(description='A source, or `c2c`.')
    document_id: int = Field(
        None,
        description='The c2c outing; absent for a partner outing, which is no '
        'document (`id` identifies it).',
    )
    url: str | None = Field(
        None, description='The report on the partner site, `null` for c2c.'
    )
    title: str
    lang: str | None = None
    date: datetime.date = Field(description='The last day.')
    date_start: datetime.date
    date_end: datetime.date
    author: PartnerAuthor | None = Field(
        None,
        description='`{user_id, name}` for a c2c outing, `{name}` (on the '
        'partner site) for a partner outing.',
    )
    activities: list[str]
    source_activity: str | None = None
    rating: PartnerRating | None = None
    steep: bool = None
    elevation_max: int | None = None
    height_diff_up: int | None = None
    orientations: list[str] = None
    snow: dict[str, Any] | None = None
    gpx_url: str | None = Field(
        None,
        description='The public GPX file of the report on the partner site (a '
        'link, under the terms of the site), `null` for c2c.',
    )
    has_track: bool = Field(
        None,
        description='The outing has a track: `GET /partner-outings/{id}/track`.',
    )
    routes: list[PartnerRouteRef] = Field(
        None,
        description='The route(s) of the outing: those of the partner site (a '
        'skitour.fr topo, a gulliver.it itinerary...), the main one first; the '
        'routes the c2c outing is associated with.',
    )
    waypoints: list[PartnerOutingWaypoint] = Field(
        None,
        description='The c2c waypoints a partner outing goes through (its '
        'summits, its start), found by the harvest from the places of the '
        'partner or the hints of the outing; by `role` then `position`. Empty '
        'for c2c (its routes lead to its waypoints). The filter `w` uses them.',
    )
    region: str | None = None
    geometry: PartnerGeometry | None = Field(
        None, description='`geom` is a GeoJSON string (EPSG:3857).'
    )
    areas: list[PartnerArea] = None
    credit: PartnerCredit
    conditions: str | None = Field(
        None,
        description='The conditions (markdown) of a c2c outing, in the locale of '
        'its title, truncated to 500 characters on a word boundary then `…`; '
        '`null` when empty, and for a partner outing.',
    )
    relation: Literal['route', 'summit', 'nearby'] = Field(
        None,
        description='Only with `for_route` or `for_waypoint` (and a known '
        'document): how the outing relates to it, the first that applies. '
        '`route`: a partner route of the outing is the route (`match`), or the '
        'c2c outing is associated to it; `summit`: the outing goes through a '
        'waypoint of the reference (a partner outing is linked to it, in any '
        'role for `for_waypoint`, as a summit for `for_route`; a c2c outing is '
        'associated to a route of it); `nearby`: the others, selected by '
        '`bbox`, `a`, `w`.',
    )
    match: PartnerMatch = Field(
        None,
        description='Only for a partner outing of relation `route`: the c2c '
        'route it is (always the route of `for_route`), the best `score` if it '
        'names several partner routes that are.',
    )


SourceStatus = Literal[
    'never_run', 'ok', 'degraded', 'blocked', 'down', 'failing', 'disabled'
]


class PartnerSource(ResponseModel):
    source: str
    site_name: str = None
    site_url: str = None
    status: SourceStatus
    status_detail: str | None = None
    last_success_at: datetime.datetime | None = None
    last_run_at: datetime.datetime | None = None
    last_fetched: int | None = None
    last_skipped: dict[str, int] = Field(
        None, description='The items skipped by reason, e.g. `parse_error`.'
    )


class PartnerOutings(ResponseModel):
    total: int
    items: list[PartnerOuting]
    sources: list[PartnerSource] = Field(
        description='The health of the sources: `source`, `status` and '
        '`last_success_at`.'
    )


class PartnerRouteWaypoint(Inline):
    document_id: int
    title: str | None = Field(
        None, description='In the language `pl`, else the usual order.'
    )
    role: Role
    outing_count: int = Field(
        description='The outings of the route linked to it in this role.'
    )


class PartnerRouteMatch(PartnerMatch):
    method: Literal['name']


class PartnerRoute(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'A route of a partner site, derived from the partner outings that '
                'name it and are linked to the c2c waypoints asked for: its counts '
                'and dates are those of those outings only, its title and link '
                'those of the most recent one. It is no document and has no stored '
                'data.'
            ),
        }
    )

    id: str = Field(description='`<source>:<id on the source>`.')
    source: str
    url: str | None = Field(
        None,
        description='The route on the partner site (the link stored with its '
        'most recent outing, or built from its id), `null` when none is known.',
    )
    title: str | None = Field(
        description='The title of the most recent outing that has one.'
    )
    outing_count: int = Field(
        description='The outings that name the route among those linked to the '
        'waypoints asked for (and in `date`, `act`).'
    )
    first_outing_date: datetime.date
    last_outing_date: datetime.date
    activities: list[str] = Field(
        description='The activities of its outings (the union).'
    )
    orientations: list[str] = Field(
        None, description='Those of the most recent outing that has some.'
    )
    height_diff_up: int | None = Field(
        None, description='That of the most recent outing that has one.'
    )
    elevation_max: int | None = Field(None, description='The highest of its outings.')
    ski_rating_min: str | None = Field(
        None, description='The lowest ski rating of its outings.'
    )
    ski_rating_max: str | None = Field(
        None, description='The highest ski rating of its outings.'
    )
    elevation_min: int | None = Field(
        None, description='The start altitude on its site, when it also gave a top.'
    )
    height_diff_access: int | None = Field(
        None, description='The height difference of the approach, on its site.'
    )
    mtb_height_diff_portages: int | None = Field(
        None, description='The height difference carried or pushed (MTB), on its site.'
    )
    route_length: int | None = Field(None, description='The length in metres.')
    ratings: dict[str, str] = Field(
        None,
        description='The ratings on the scale of a c2c route, by the name of the '
        'c2c field (`global_rating`, `rock_free_rating`, `ice_rating`...).',
    )
    grades_raw: dict[str, str] = Field(
        None,
        description='The grades as the site writes them (`grade_hike`: `EE`): '
        'the scales c2c does not have.',
    )
    start: JsonObject | None = Field(
        None,
        description='The start on its site: `name`, `elevation`, `lon`, `lat`.',
    )
    waypoints: list[PartnerRouteWaypoint] = Field(
        description='The c2c waypoints its outings are linked to (all of them, '
        'not only the one asked for), the summits first, then the most '
        'visited; a merged waypoint is served as the one it was merged into.'
    )
    geometry: PartnerGeometry | None = Field(
        None,
        description='The point of the most recent outing that has one: `geom` '
        'is a GeoJSON string (EPSG:3857), `quality` how precisely the point is '
        'known (`summit`, `start`, `area_centroid`...).',
    )
    credit: PartnerCredit
    match: PartnerRouteMatch | None = Field(
        description='The c2c route this one is, found by comparing the titles '
        'with those of the c2c routes of the same waypoints that share an '
        'activity; `null` when none is sure (nothing like enough, or several as '
        'like).'
    )


class PartnerRoutes(ResponseModel):
    total: int
    items: list[PartnerRoute] = Field(
        description='By last outing, newest first, then by outing count.'
    )


class PartnerSources(ResponseModel):
    sources: list[PartnerSource]


class PartnerTrackProperties(Inline):
    source: str = None
    url: str = Field(None, description='The report.')
    gpx_url: str = Field(None, description='The GPX file.')
    author: str | None = None
    attribution: str = Field(
        None,
        description='To show with the track: `© <author> / <site> — <licence>`.',
    )
    licence: str | None = None
    point_count: int | None = None
    simplified: bool = None


class PartnerTrack(ResponseModel):
    """A GeoJSON Feature, its geometry in EPSG:4326."""

    type: Literal['Feature']
    id: str
    geometry: JsonObject = Field(description='A MultiLineString: lon, lat (WGS 84).')
    properties: PartnerTrackProperties
