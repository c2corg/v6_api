"""The answers of the public transport searches (web.navitia) and coverages."""
# Navitia's answers are passed through as they are: only what our code adds
# or guarantees is described, the rest is left open, with a link to
# Navitia's documentation.

from typing import Literal

from pydantic import ConfigDict, Field, RootModel

from c2corg_api.models.common.attributes import coverage_types
from c2corg_api.web.responses import JsonObject, RawAnswer, ResponseModel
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


JOB_PROGRESS = RawAnswer(
    description='The progress of the search, as [server-sent events]'
    '(https://html.spec.whatwg.org/multipage/server-sent-events.html) (e.g. '
    'with an `EventSource`), every half second until it ends:\n\n'
    '- a message (no `event`) whose `data` is the progress, '
    '`{"progress", "total", "found", "not_found"}`: the documents searched, '
    'their number, those reachable and those not (integers);\n'
    '- then `event: done` (`data: done`) when it is done: its result is read '
    'with `/result/{job_id}`;\n'
    '- or `event: error`, whose `data` is `{"id", "message"}`: the search '
    'failed (`id` an error id of Navitia, e.g. `date_out_of_bounds`, else '
    '`job_error`), the job is unknown or expired (`unknown_job`, then without '
    'progress before), or it takes too long (`timeout`, after 10 minutes).\n\n'
    'The stream ends after `done` or `error`.',
    media_type='text/event-stream',
    schema={
        'type': 'string',
        'examples': [
            'data: {"progress": 12, "total": 12, "found": 3, "not_found": 9}'
            '\n\nevent: done\ndata: done\n\n'
        ],
    },
)
