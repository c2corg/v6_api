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
                'source>`, `c2c:<document_id>`. A partner route is no document: '
                'this is the copy each outing keeps of it, its title when the outing '
                'was read (`routes` of the answer, with `for_route` or '
                '`for_waypoint`, and `GET /partner-routes` have the route itself).'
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
    """The c2c route a partner route is (`match` of a route and of an outing)."""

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


class PartnerRouteWaypoint(Inline):
    document_id: int
    title: str | None = Field(
        None, description='In the language `pl`, else the usual order.'
    )
    role: Role
    method: Literal['manual', 'name', 'geom', 'name_geom', 'outing'] = Field(
        description='How the link was found: from a place the site gives of the '
        'route (`name`, `geom`, `name_geom`), or from the outings that followed '
        "the route alone (`outing`); `manual` is a moderator's."
    )
    score: float | None = Field(
        None,
        description='The distance in metres (`geom`, `name_geom`), the number of '
        'outings that agree (`outing`), none for a name alone.',
    )


class PartnerRouteMatch(PartnerMatch):
    method: Literal['name']


class PartnerRoute(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'A route of a partner site, shaped as an item of a list of c2c '
                'routes where the fields are the same: the facts have the names of '
                'the c2c route fields. It is no document (`document_id` is null): '
                '`id` identifies it. Its title, link and facts are those the site '
                "gave, the most recent outing's first; its counts and dates are "
                'those of the outings that name it (in `date`, `act` if given).'
            ),
        }
    )

    type: Literal['r'] = Field(description='A route.')
    id: str = Field(description='`<source>:<id on the source>`.')
    source: str
    document_id: int | None = Field(
        None, description='Always null: a partner route is no c2c document.'
    )
    url: str | None = Field(
        None,
        description='The route on the partner site (built from its id, or the '
        'link stored with it), `null` when none is known.',
    )
    title: str
    lang: str | None = None
    activities: list[str] = Field(
        description='The activities of its outings (the union).'
    )
    elevation_min: int | None = Field(
        None, description='The start altitude, when the site also gave a top.'
    )
    elevation_max: int | None = Field(
        None, description='What the site says, else that of an outing.'
    )
    height_diff_up: int | None = Field(
        None, description='What the site says, else that of an outing.'
    )
    height_diff_access: int | None = Field(
        None, description='The height difference of the approach.'
    )
    mtb_height_diff_portages: int | None = Field(
        None, description='The height difference carried or pushed (MTB).'
    )
    route_length: int | None = Field(None, description='The length in metres.')
    orientations: list[str] = Field(
        None, description='What the site says, else that of an outing.'
    )
    ski_rating: str | None = Field(
        None,
        description='The hardest passage, as the c2c field: what the site says, '
        'else the highest of an outing.',
    )
    ski_rating_min: str | None = Field(
        None, description='The easiest passage (c2c has no such field).'
    )
    ski_exposition: str | None = None
    global_rating: str | None = None
    engagement_rating: str | None = None
    rock_free_rating: str | None = None
    rock_required_rating: str | None = None
    ice_rating: str | None = None
    mixed_rating: str | None = None
    hiking_rating: str | None = None
    snowshoe_rating: str | None = None
    via_ferrata_rating: str | None = None
    mtb_up_rating: str | None = None
    mtb_down_rating: str | None = None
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
        description='The c2c waypoints the route leads to (its summits, its '
        'start): the summits first, then by position; a merged waypoint is '
        'served as the one it was merged into.'
    )
    geometry: PartnerGeometry | None = Field(
        None,
        description='Its start when the site gives it (`quality` `start`), else '
        'the point of its newest outing: `geom` is a GeoJSON string (EPSG:3857).',
    )
    areas: list[PartnerArea] = None
    credit: PartnerCredit
    licence: str | None = Field(
        None,
        description='The licence of the facts the site publishes, when it has one '
        '(`CC BY-SA 4.0` for a topo guide); not of the figures taken from outings.',
    )
    outing_count: int = Field(
        description='The outings that name the route (in `date` and of the '
        '`act` given, if any).'
    )
    first_outing_date: datetime.date
    last_outing_date: datetime.date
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


class PartnerOutings(ResponseModel):
    total: int
    items: list[PartnerOuting]
    routes: list[PartnerRoute] = Field(
        None,
        description='Only with `for_route` or `for_waypoint` (and a known '
        'document): the partner routes the partner outings of `items` name, one '
        'each, as `GET /partner-routes` serves them (without a `date` window), '
        'to show next to the outings: an outing belongs to the route of '
        '`routes[].id` named by its `routes`.',
    )
    sources: list[PartnerSource] = Field(
        description='The health of the sources: `source`, `status` and '
        '`last_success_at`.'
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
