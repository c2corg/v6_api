"""The answer of the avalanche regions (web.avalanche_regions, #2684)."""

import datetime
from typing import Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel

Position = tuple[float, float]
Ring = list[Position]
Polygon = list[Ring]


class MultiPolygon(Inline):
    type: Literal['MultiPolygon']
    coordinates: list[Polygon] = Field(
        description='WGS84, rounded to about a meter (5 decimals).'
    )


class RegionProperties(Inline):
    id: str = Field(description='The EAWS region id.')
    name: str = Field(description='In the language asked, else English, else the id.')
    country: str = Field(description='The id prefix (`CH`, `IT-25`).')
    provider: str | None = Field(
        None,
        description='Who publishes a bulletin of this region: `null` here '
        '(the coverage/provider registry is c2corg/v6_api#2683, #2684 PR 3b).',
    )
    startDate: datetime.date  # noqa: N815
    endDate: datetime.date | None = Field(  # noqa: N815
        None, description='`null`: still current.'
    )


class RegionFeature(Inline):
    type: Literal['Feature']
    id: str = Field(description='The EAWS region id, as `properties.id`.')
    geometry: MultiPolygon
    properties: RegionProperties


class AvalancheRegions(ResponseModel):
    """The EAWS micro-regions valid on `date`, as a GeoJSON FeatureCollection.

    In EPSG:4326 (`simplified=1`: generalized for display, see
    c2corg/v6_api#2684). Not the regions a route or outing is in (#2685): a
    server-side helper for that, not a route yet (see docs/harvest.md).
    """

    type: Literal['FeatureCollection']
    features: list[RegionFeature]
