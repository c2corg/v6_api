"""The answer of the avalanche days (web.avalanche_days)."""

import datetime
from typing import Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel


class DangerBand(Inline):
    lower: str | None = Field(
        description='The lower bound (meters, or `treeline`), `null` without.'
    )
    upper: str | None = Field(
        description='The upper bound (meters, or `treeline`), `null` without.'
    )
    rating: int | None = Field(description='1 (low) to 5 (very high), `null` without.')
    period: str | None = Field(
        description='`all_day`, `earlier` or `later` (CAAML `validTimePeriod`).'
    )


class Danger(Inline):
    max: int | None = Field(
        description='The highest rating of the day, 1 (low) to 5 (very high). '
        '`null` for a bulletin without rating (no snow), which is not a low '
        'danger.'
    )
    low: int | None = Field(
        description='The rating below `elevationBound`, the rating of the day '
        'without bound; `null` with more bounds (see `bands`).'
    )
    high: int | None = Field(
        description='The rating above `elevationBound`, the rating of the day '
        'without bound; `null` with more bounds (see `bands`).'
    )
    elevationBound: str | None = Field(  # noqa: N815
        description='The elevation bound (meters, or `treeline`) when the '
        'ratings have one, else `null`.'
    )
    bands: list[DangerBand] = Field(description='All the ratings, as given.')
    trend: Literal['decreasing', 'steady', 'increasing'] | None = Field(
        description='The evolution **after** this day, not since the day before.'
    )
    problems: list[str] = Field(
        description='The avalanche problems (CAAML), as published.'
    )
    aspects: list[str] = Field(
        description='The aspects of the problems (and the most dangerous ones of '
        'Météo-France), `N` to `NW`, clockwise.'
    )
    validEnd: datetime.datetime | None = Field(  # noqa: N815
        description='The end of the validity of the bulletin (ISO 8601), `null` '
        'when not known.'
    )
    groupId: str | None = Field(  # noqa: N815
        description='Equal for the regions sharing a bulletin; `null` groups '
        'nothing. It changes at each publication.'
    )


class NewSnow(Inline):
    elevation: int = Field(description='Meters.')
    min: int = Field(description='Centimetres in 24 h.')
    max: int = Field(description='Centimetres in 24 h, `min` with one figure.')
    forecast: bool = Field(
        description='The day was not over, or not yet reported, at the time of '
        'publication.'
    )


class SnowDepth(Inline):
    elevation: int = Field(description='Meters.')
    north: int | None = Field(description='Centimetres on north slopes.')
    south: int | None = Field(description='Centimetres on south slopes.')


class SnowLimit(Inline):
    north: int | None = Field(description='Meters.')
    south: int | None = Field(description='Meters.')


class Snow(Inline):
    """Raw figures: a missing one is `null` or left out, `0` is a measure."""

    new: list[NewSnow] = Field(description='The new snow, by ascending elevation.')
    depth: list[SnowDepth] = Field(
        description='The depth of the snow, by ascending elevation.'
    )
    limit: SnowLimit | None = Field(
        description='The lower limit of the continuous snow cover.'
    )


class AvalancheDay(Inline):
    region: str = Field(description='An EAWS region id.')
    date: datetime.date
    danger: Danger | None = Field(
        None,
        description='The danger of the day a bulletin is *valid for*. Absent '
        'when not in `include`, `null` without data that day.',
    )
    snow: Snow | None = Field(
        None,
        description='The snow of the day it *fell or was measured*. Absent when '
        'not in `include`, `null` without data that day.',
    )


class AvalancheDays(ResponseModel):
    """A row by region and day, sorted by date then region."""

    days: list[AvalancheDay]
