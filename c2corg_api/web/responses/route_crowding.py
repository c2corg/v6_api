"""The crowding of a route by month (web.route_crowding)."""

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, ResponseModel


class Frequentation(Inline):
    """The outings of a month by what they say of the crowd (frequentation)."""

    quiet: int = Field(description='Those saying it was quiet.')
    some: int = Field(description='Those saying there were some people.')
    crowded: int = Field(description='Those saying it was crowded.')
    overcrowded: int = Field(description='Those saying it was overcrowded.')


class CrowdingMonth(Inline):
    """A month of a route, with outings."""

    month: int = Field(description='The month, from 1 (January) to 12.')
    outings: int = Field(description='The outings of the route in this month.')
    frequentation: Frequentation = Field(
        description='Those of them telling how crowded it was, by answer.'
    )
    in_season: bool = Field(
        description='Whether the month has 5 % of the outings of the route or more.'
    )


class RouteCrowding(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'How crowded a route is: by month, its outings of the last 5 '
                'years (10 for a route with few outings) and what they say of '
                'the crowd (frequentation), and the route ranked among the '
                'routes of the same activity. Computed again every night. Empty '
                '(`months` without items) for a route with fewer than 20 '
                'outings.'
            ),
        }
    )

    outings: int = Field(description='The outings counted, 0 when too few.')
    rated: int = Field(description='Those of them that tell how crowded it was.')
    rank: float | None = Field(
        description='The share of the routes of the same activity that are less '
        'crowded, from 0 to 1; `null` with fewer than 10 outings telling it.'
    )
    months: list[CrowdingMonth] = Field(
        description='The months with outings, from January to December.'
    )
