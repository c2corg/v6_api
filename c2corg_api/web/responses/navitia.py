"""The answers of the public transport searches (web.navitia) and coverages."""
# Navitia's answers are passed through as they are: only what our code adds
# or guarantees is described, the rest is left open, with a link to
# Navitia's documentation.

from typing import Literal

from pydantic import ConfigDict, Field, RootModel

from c2corg_api.models.common.attributes import coverage_types
from c2corg_api.web.responses import JsonObject, ResponseModel
from c2corg_api.web.responses.documents import Documents

CoverageType = Literal[tuple(coverage_types)]


class NavitiaJourneys(ResponseModel):
    model_config = ConfigDict(
        extra='allow',
        json_schema_extra={
            'description': (
                'The answer of the journeys of Navitia, as it is: see '
                '[its documentation](https://doc.navitia.io/#journeys).'
            ),
        },
    )


class IsochroneDocuments(Documents):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The documents (routes or waypoints) matching the filters with '
                'an access waypoint inside the isochrone, as the listings '
                'answer them; `total` counts them all.'
            ),
        }
    )

    isochron_geom: JsonObject | Literal[''] = Field(
        description='The geometry (GeoJSON, WGS 84) of the isochrone as Navitia '
        'answers it (see [its documentation](https://doc.navitia.io/#isochrones)), '
        'an empty string when Navitia found none (and no document then).'
    )


class NavitiaJob(ResponseModel):
    """A started search: its progress and its result are read with its id."""

    job_id: str = Field(description='A UUID.')


class NavitiaJobResult(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The state of a search: `{status: running}`, `{status: done, '
                'result}`, `{status: error, message}`; `{error: unknown_job_id}` '
                'for an unknown (or expired) job.'
            ),
        }
    )

    status: str = Field(
        None,
        description='`running`, `done` or `error`; another value with `error` '
        '`unknown_status`.',
    )
    result: Documents = Field(
        None,
        description='The documents (routes or waypoints) reachable, as the '
        'listings answer them: all of them, `total` is their number.',
    )
    message: str = Field(
        None,
        description='Why the search failed: an error id of Navitia (e.g. '
        '`no_solution`), or a message.',
    )
    error: Literal['unknown_job_id', 'unknown_status'] = None


class Coverage(RootModel[CoverageType | None]):
    """The Navitia coverage of the point, `null` outside them."""


class Coverages(RootModel[list[CoverageType]]):
    """The Navitia coverages the geometry intersects."""
