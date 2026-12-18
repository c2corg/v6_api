"""The answers of the avalanche bulletins (web.avalanche_bulletins)."""
# The bulletins are CAAML v6, as their services publish them: only what our
# code reads or adds is described, the rest is left open.

import datetime

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, JsonObject, RawAnswer, ResponseModel


class CaamlRegion(Inline):
    model_config = ConfigDict(extra='allow')

    regionID: str = Field(description='An EAWS region id.')  # noqa: N815


class CaamlValidTime(Inline):
    model_config = ConfigDict(extra='allow')

    startTime: str = Field(  # noqa: N815
        description='ISO 8601, in CET when without offset.'
    )
    endTime: str = Field(  # noqa: N815
        description='ISO 8601, in CET when without offset.'
    )


class CaamlBulletin(ResponseModel):
    model_config = ConfigDict(
        extra='allow',
        json_schema_extra={
            'description': (
                'A bulletin in CAAML v6 (JSON), as its service publishes it: see '
                '[CAAML](https://www.caaml.org/). For the bulletins of '
                'Météo-France, converted from their BRA; for those of the SLF, '
                'without their weather (`customData.CH.weather`).'
            ),
        },
    )

    regions: list[CaamlRegion]
    validTime: CaamlValidTime  # noqa: N815
    source: JsonObject = Field(
        None,
        description='Its `provider` (`name`, `website`), for the attribution: '
        'set by c2c when the service does not give it.',
    )
    customData: JsonObject = Field(  # noqa: N815
        None,
        description='`ALBINA.mainDate`: the day the bulletin is valid for '
        '(YYYY-MM-DD), set by c2c when the service does not give it.',
    )


class AvalancheBulletins(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The bulletins covering the region (or one of its '
                'sub-regions), in the language asked when its service publishes '
                'it, else English. For `latest`, those still valid: none out of '
                'season.'
            ),
        }
    )

    bulletins: list[CaamlBulletin]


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


class RegionDanger(Inline):
    regionId: str = Field(description='An EAWS region id.')  # noqa: N815
    maxRating: int | None = Field(  # noqa: N815
        description='The highest rating of the day, 1 (low) to 5 (very high), '
        '`null` without.'
    )
    ratingLow: int | None = Field(  # noqa: N815
        description='The rating below `elevationBound`, the rating of the day '
        'without bound; `null` with more bounds (see `bands`).'
    )
    ratingHigh: int | None = Field(  # noqa: N815
        description='The rating above `elevationBound`, the rating of the day '
        'without bound; `null` with more bounds (see `bands`).'
    )
    elevationBound: str | None = Field(  # noqa: N815
        description='The elevation bound (meters, or `treeline`) when the '
        'ratings have one, else `null`.'
    )
    bands: list[DangerBand] = Field(description='All the ratings, as given.')
    problems: list[str] = Field(description='The avalanche problems (CAAML).')
    aspects: list[str] = Field(
        description='The aspects of the problems (and the most dangerous ones of '
        'Météo-France), `N` to `NW`.'
    )


class RatingsDay(Inline):
    date: datetime.date
    maxRating: int | None = Field(  # noqa: N815
        description='The highest rating of the regions, `null` without.'
    )
    regions: list[RegionDanger] = Field(
        description='The region and its sub-regions with a bulletin that day.'
    )


class AvalancheRatings(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The danger of the region and of its sub-regions, by day (oldest '
                'first), from their latest bulletin of the day; the days '
                'without bulletin are left out.'
            ),
        }
    )

    days: list[RatingsDay]


class RegionRating(Inline):
    regionId: str = Field(description='An EAWS region id.')  # noqa: N815
    mainDate: datetime.date = Field(  # noqa: N815
        description='The day this rating is for: in `latest`, may differ by '
        'region (a service publishes for tomorrow before another does).'
    )
    maxRating: int | None = Field(  # noqa: N815
        description='The highest rating of the day, 1 (low) to 5 (very high), '
        '`null` without.'
    )
    ratingLow: int | None = Field(  # noqa: N815
        description='The rating below `elevationBound`, the rating of the day '
        'without bound; `null` with more bounds.'
    )
    ratingHigh: int | None = Field(  # noqa: N815
        description='The rating above `elevationBound`, the rating of the day '
        'without bound; `null` with more bounds.'
    )
    elevationBound: str | None = Field(  # noqa: N815
        description='The elevation bound (meters, or `treeline`) when the '
        'ratings have one, else `null`.'
    )
    problems: list[str] = Field(description='The avalanche problems (CAAML).')
    aspects: list[str] = Field(
        description='The aspects of the problems (and the most dangerous ones of '
        'Météo-France), `N` to `NW`.'
    )
    validEnd: datetime.datetime | None = Field(  # noqa: N815
        description='The end of the validity of the bulletin this rating is '
        'from (ISO 8601), `null` without one to know (a row from before '
        'c2corg/v6_api#2684, whose bulletin was already pruned).'
    )
    groupId: str | None = Field(  # noqa: N815
        description='How the service groups this region with others in its '
        'bulletin (the bulletin row it is from): a display hint only, not '
        'an id to rely on. `null` without a stored bulletin.'
    )


class AvalancheRatingsAll(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The danger of every region with a rating, one row each (`null` '
                'ratings: a region with no distinct one, see `maxRating`). A '
                'region with nothing stored (not harvested, or stale for '
                '`latest`) is left out.'
            ),
        }
    )

    regions: list[RegionRating]


BULLETIN_PDF = RawAnswer(
    description='The PDF of the last bulletin of Météo-France for the massif.',
    media_type='application/pdf',
    schema={'type': 'string', 'format': 'binary'},
    headers={
        'Content-Disposition': {
            'description': 'Shown in the browser, as `BRA-<region_id>.pdf`.',
            'schema': {'type': 'string'},
        },
    },
)
