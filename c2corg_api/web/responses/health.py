"""The answer of the health check (web.health)."""

from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, ResponseModel

Status = Literal['ok', 'error']


class HarvesterStatus(Inline):
    """The state of a harvester: its enabled sources."""

    sources: int = Field(description='Its enabled sources.')
    failing: int = Field(description='Those of them whose last fetch failed.')
    last_run: datetime | None = Field(
        description='The last fetch that succeeded, of any of them.'
    )
    errors: list[str] = Field(
        description='The first 20 failing source ids, sorted by id.'
    )


class Health(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The version of the API and the state of its components. The '
                'same answer with a 500 when PostgreSQL does not answer, and a '
                '404 in maintenance mode; a failing Elasticsearch, Redis or '
                'harvest source does not fail it.'
            ),
        }
    )

    version: str | None = Field(
        description='The commit of the code, also the key of the caches.'
    )
    describe: str = Field(
        description='`git describe --tags --always` of the commit, empty if not known.'
    )
    commit_date: str = Field(
        description='The date of the commit (ISO 8601), empty if not known.'
    )
    pg: Status = Field(description='Whether PostgreSQL answers.')
    harvest: dict[str, HarvesterStatus] | None = Field(
        description='By harvester (e.g. a partner site), its sources; `null` if '
        'it could not be read.'
    )
    es: Status = Field(description='Whether Elasticsearch answers.')
    es_indexed_docs: int | None = Field(
        description='The documents in the search indices, `null` if Elasticsearch '
        'does not answer.'
    )
    last_es_syncer_run: str = Field(
        description='The time the search indices are synchronized to (ISO '
        '8601; the oldest of them), empty if not known.'
    )
    redis: Status = Field(description='Whether Redis answers.')
    redis_keys: int | None = Field(
        description='The keys in Redis, `null` if it does not answer.'
    )
    maintenance_mode: bool = Field(
        description='In maintenance: the answer is a 404, and the load balancer '
        'takes the server out of its pool.'
    )
