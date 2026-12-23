"""The crowding of a route by month (web.route_crowding)."""

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, ResponseModel


class CrowdingMonth(Inline):
    """A month of a route, with outings."""

    month: int = Field(description='The month, from 1 (January) to 12.')
    outings: int = Field(description='The outings of the route in this month.')
    rated: int = Field(description='Those of them that tell how crowded it was.')
    in_season: bool = Field(
        description='Whether the month has 5 % of the outings of the route or more.'
    )
    rank: float | None = Field(
        description='The share of the months in season of the routes of the same '
        'activity that are less crowded, from 0 (the least crowded) to 1; `null` '
        'out of season.'
    )


class RouteCrowding(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'How crowded a route is, by month, from what its outings of the '
                'last 5 years (10 for a route with few outings) tell '
                '(frequentation), ranked among the routes of the same activity. '
                'Computed again every night. Empty (`months` without items) for a '
                'route with fewer than 20 outings.'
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
