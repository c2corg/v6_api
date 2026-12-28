"""The answers of the airspaces (web.airspaces, c2corg/c2c_ui#5359)."""

from typing import Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, RawAnswer, ResponseModel

MEDIA_TYPE = 'application/vnd.mapbox-vector-tile'

AIRSPACE_TILE = RawAnswer(
    description=(
        'A Mapbox vector tile of one layer, `airspaces`: a polygon by airspace '
        '(data © openAIP, CC BY-NC 4.0: credit it where the layer is shown), '
        'with `openaip_id`, `name`, `type` (openAIP: 1 restricted, 2 danger, '
        '3 prohibited, 4 CTR, 7 TMA, 21 gliding sector, 28 aerial sporting '
        'or recreational activity, 34 LTA...), `icao_class` (0 A ... 6 G, '
        '8 SUA) '
        'and the limits `lower_value`, `lower_unit`, `lower_datum`, '
        '`upper_value`, `upper_unit`, `upper_datum` (unit 0 m, 1 ft, 6 FL; '
        'datum 0 GND, 1 MSL, 2 STD). Empty under zoom 5, none above zoom 12 '
        '(the map overzooms).'
    ),
    media_type=MEDIA_TYPE,
    schema={'type': 'string', 'format': 'binary'},
)

Position = tuple[float, float]
Ring = list[Position]
Polygon = list[Ring]


class AirspaceGeometry(Inline):
    type: Literal['MultiPolygon']
    coordinates: list[Polygon] = Field(
        description='WGS84, rounded to about a meter (5 decimals).'
    )


class AirspaceProperties(Inline):
    openaip_id: str = Field(description='The openAIP `_id` of the airspace.')
    name: str
    type: int = Field(
        description='openAIP: 1 restricted, 2 danger, 3 prohibited, 4 CTR, '
        '7 TMA, 21 gliding sector, 28 aerial sporting or recreational '
        'activity, 34 LTA...'
    )
    icao_class: int | None = Field(description='0 A ... 6 G, 8 SUA.')
    lower_value: int | None
    lower_unit: int | None = Field(description='0 m, 1 ft, 6 FL.')
    lower_datum: int | None = Field(description='0 GND, 1 MSL, 2 STD.')
    upper_value: int | None
    upper_unit: int | None = Field(description='0 m, 1 ft, 6 FL.')
    upper_datum: int | None = Field(description='0 GND, 1 MSL, 2 STD.')


class AirspaceFeature(Inline):
    type: Literal['Feature']
    id: str = Field(description='The openAIP id, as `properties.openaip_id`.')
    geometry: AirspaceGeometry
    properties: AirspaceProperties


class Airspaces(ResponseModel):
    """The airspaces over a box, as a GeoJSON FeatureCollection (WGS84).

    Those whose box overlaps the one asked (data © openAIP, CC BY-NC 4.0:
    credit it where they are shown), each once: the page tells which ones a
    track or its points really cross, as for the sensitive areas of
    Biodiv'Sports (c2corg/c2c_ui#5359).
    """

    type: Literal['FeatureCollection']
    features: list[AirspaceFeature]
