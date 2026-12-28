"""The answers of the weather stations (web.weather_stations)."""

import datetime
from typing import Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel


class LatestValue(Inline):
    value: float
    time: datetime.datetime = Field(description='When it was measured (UTC).')


class WeatherStationProperties(Inline):
    id: str = Field(description='`<provider>:<code>`.')
    provider: str
    network: str | None = Field(
        description='Who runs the station, when the provider relays several.'
    )
    code: str = Field(description='The code of the provider.')
    name: str
    country: str = Field(description='ISO 3166-1 alpha-2.')
    elevation: int | None = Field(description='Metres.')
    kind: Literal['automatic', 'manual'] = Field(
        description='`manual`: read by an observer, once or twice a day.'
    )
    sensors: list[str] = Field(
        description='`snow_depth`, `temperature`, `wind`, `humidity`, `precipitation`.'
    )
    metadata_url: str | None = Field(
        description='The page or PDF of the provider about the station.'
    )
    attribution: str = Field(description='To show with any of its data.')
    license: str
    last_observation: datetime.datetime | None
    latest: dict[str, LatestValue] = Field(
        description='By variable (`snow_depth`, cm; `temperature`, °C; '
        '`wind_speed`, m/s...), each with its own time. `precipitation_24h` (mm) '
        'is there when the property of this name is not `null`.'
    )
    snow_depth_change_24h: float | None = Field(
        description='cm: the latest trusted snow depth less the one of about a day '
        'before it (18 to 36 h), `null` without.'
    )
    snow_depth_change_7d: float | None = Field(
        description='cm: the latest trusted snow depth less the one of 7 days '
        'before it (within a day), `null` without.'
    )
    precipitation_24h: float | None = Field(
        description='mm: the precipitation of the 24 h up to '
        '`latest.precipitation_24h.time`, `null` when unknown or incomplete.'
    )
    region: str | None = Field(
        description='The avalanche micro-region valid today the station is in '
        '(`FR-14`, see `/avalanche/regions`), `null` outside them.'
    )
    distance: int | None = Field(None, description='Metres from `near`, only with it.')


class StationPoint(Inline):
    type: Literal['Point']
    coordinates: tuple[float, float] = Field(description='`[lon, lat]` (WGS84).')


class WeatherStationFeature(Inline):
    type: Literal['Feature']
    id: str
    geometry: StationPoint
    properties: WeatherStationProperties


class WeatherStations(ResponseModel):
    """The weather stations, as a GeoJSON FeatureCollection (WGS84)."""

    type: Literal['FeatureCollection']
    features: list[WeatherStationFeature]


class WeatherObservations(ResponseModel):
    """The series of a station, at the cadence of its provider."""

    station: WeatherStationProperties
    times: list[datetime.datetime] = Field(description='The end of each measure (UTC).')
    series: dict[str, list[float | None]] = Field(
        description='By variable, one value by time, null when not measured or '
        'doubtful: `snow_depth`, `snow_depth_checked`, `new_snow` (cm), '
        '`new_snow_hours`, `temperature`, `temperature_min`, `temperature_max` '
        '(°C), `wind_speed`, `wind_gust` (m/s), `wind_direction`, '
        '`wind_gust_direction` (degrees), `humidity` (%), `precipitation_1h` (mm).'
    )
