"""The answers of the map overlays and of the peaks (web.document_map)."""

from datetime import date
from typing import Literal

from pydantic import ConfigDict, Field

from c2corg_api.models.common import attributes
from c2corg_api.web.responses import Inline, ResponseModel


def _enum(values):
    return Literal[tuple(values)]


class HeatmapBucket(Inline):
    """A cell of the grid, at the centroid of its documents."""

    x: int = Field(description='EPSG:3857, in meters.')
    y: int = Field(description='EPSG:3857, in meters.')
    count: int = Field(description='The documents of the cell.')


class Heatmap(ResponseModel):
    """The density of the documents in the box: the cells that have some."""

    buckets: list[HeatmapBucket]


class TrackGeometry(Inline):
    """The track."""

    geom_detail: str = Field(
        description='The track as GeoJSON text (EPSG:3857, in 2D), simplified '
        'to about a pixel of the map.'
    )


class MapTrack(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The track of a document, its title and, to tell the tracks '
                'apart, its activities, dates and ratings: those the document '
                'has and sets. The track of a partner outing (`partners=1`) has '
                'an `id`, a `source` and a `url` instead of a `document_id`.'
            ),
        }
    )

    document_id: int = Field(None, description='Not for a partner outing.')
    id: str = Field(
        None,
        description='Of a partner outing only: `<source>:<id on the source>`, as '
        'in the listing of the partner outings.',
    )
    source: str = Field(
        None, description='Of a partner outing only: `skitour`, `gulliver`...'
    )
    author: str = Field(
        None,
        description='Of a partner outing only: its author on the partner site '
        '(the credit of the track is the author and the `source`).',
    )
    url: str = Field(
        None, description='Of a partner outing only: its report on the partner site.'
    )
    type: Literal['o', 'r'] = Field(description='An outing or a route.')
    title: str | None = Field(
        description='In the language asked (`pl`), else in the best other one, '
        'with the prefix of a route (`prefix : title`).'
    )
    geometry: TrackGeometry
    activities: list[_enum(attributes.activities)] = None
    date_start: date = Field(None, description='Of an outing.')
    date_end: date = Field(None, description='Of an outing.')
    global_rating: _enum(attributes.global_ratings) = None
    via_ferrata_rating: _enum(attributes.via_ferrata_ratings) = None
    rock_free_rating: _enum(attributes.climbing_ratings) = None
    rock_required_rating: _enum(attributes.climbing_ratings) = None
    aid_rating: _enum(attributes.aid_ratings) = None
    engagement_rating: _enum(attributes.engagement_ratings) = None
    risk_rating: _enum(attributes.risk_ratings) = None
    equipment_rating: _enum(attributes.equipment_ratings) = None
    exposition_rock_rating: _enum(attributes.exposition_rock_ratings) = None
    ice_rating: _enum(attributes.ice_ratings) = None
    mixed_rating: _enum(attributes.mixed_ratings) = None
    ski_rating: _enum(attributes.ski_ratings) = None
    ski_exposition: _enum(attributes.exposition_ratings) = None
    labande_global_rating: _enum(attributes.global_ratings) = None
    labande_ski_rating: _enum(attributes.labande_ski_ratings) = None
    snowshoe_rating: _enum(attributes.snowshoe_ratings) = None
    hiking_rating: _enum(attributes.hiking_ratings) = None
    mtb_up_rating: _enum(attributes.mtb_up_ratings) = None
    mtb_down_rating: _enum(attributes.mtb_down_ratings) = None
    hiking_mtb_exposition: _enum(attributes.exposition_ratings) = None


class MapTracks(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The tracks crossing the box, the most recent first. Too many '
                'of them: none, and `truncated` (with `recent`, the most recent '
                'ones, and `truncated` if there are more).'
            ),
        }
    )

    documents: list[MapTrack]
    truncated: bool = Field(description='The box has more tracks than answered.')
    count: int = Field(
        None,
        description='With `truncated`, the tracks of the box, when known: '
        'counted by their boxes, a little more than those crossing it.',
    )
    count_capped: bool = Field(
        None,
        description='With `count`: there are more tracks than counted.',
    )


Peak = tuple[
    int,
    Literal['summit', 'pass'],
    int | None,
    float,
    float,
    str | None,
]


class Peaks(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The summits and the passes of the box, each as `[document_id, '
                'waypoint_type, elevation, lon, lat, title]` (EPSG:4326; the '
                'title in the language asked, `pl`, else in the best other one).'
            ),
        }
    )

    peaks: list[Peak]
    truncated: bool = Field(description='The box has more peaks than answered (10000).')
