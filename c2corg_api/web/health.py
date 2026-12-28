"""The health check: the API version and the status of its components."""
# The load balancer probes it (HEAD /health) and takes a server out of the
# pool while it answers 404: that is the maintenance mode, entered by
# creating the file maintenance_mode.txt in the working directory.

import logging
from os.path import isfile

from fastapi import Request, Response

from c2corg_api.caching import cache_document_detail
from c2corg_api.harvest import runner
from c2corg_api.models import es_sync
from c2corg_api.search import elasticsearch_config, index_pattern, sync_status
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.cors import origin_allowed
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.responses.health import Health

log = logging.getLogger(__name__)

MAINTENANCE_FILE = 'maintenance_mode.txt'


def include(app):
    """Add the routes of this module to the FastAPI application."""
    # routes are added to the application itself rather than through an
    # APIRouter, which FastAPI keeps nested: the dispatcher and the CORS
    # middleware read the route list
    app.add_api_route(
        '/health',
        health,
        methods=['GET', 'HEAD'],
        operation_id='health',
        summary='Get the version of the API and its status',
        tags=[tags.SERVICE],
        # the same answer: PostgreSQL does not answer, the maintenance mode
        responses={
            500: _health('PostgreSQL does not answer.'),
            404: _health('In maintenance mode: out of the pool of the load balancer.'),
        },
    )


def _health(description):
    schema = {'$ref': '#/components/schemas/Health'}
    return {
        'description': description,
        'content': {'application/json': {'schema': schema}},
    }


def health(request: Request, response: Response):
    """Return the API version and the status of its components."""
    # the git revision, PostgreSQL, the last run of the ES syncer, the harvest
    # sources, ES and its number of documents, Redis and its number of keys,
    # the maintenance mode
    origin = request.headers.get('Origin')
    if origin and not origin_allowed(origin):
        # as the other routes (see web.checks.validate_origin)
        return error_response([('header', 'Origin', f'{origin} not allowed')])
    status = _version_status(request.app.state.settings)
    with request_session() as session:
        if not _add_database_status(status, session):
            response.status_code = 500
        _add_harvest_status(status, session)
    _add_es_status(status)
    _add_redis_status(status)
    if _add_maintenance_mode_status(status):
        response.status_code = 404
    return status


def _version_status(settings):
    # version: the commit SHA, also the cache key (cache_version); describe
    # (git describe --tags --always) and commit_date (the committer date, ISO
    # 8601) tell where it sits relative to the releases and how recent it is.
    # The CI Docker job passes them as build arguments; empty elsewhere.
    return {
        'version': settings.get('cache_version'),
        'describe': settings.get('version.describe') or '',
        'commit_date': settings.get('version.commit_date') or '',
    }


def _add_database_status(status, session):
    success = False
    try:
        es_sync.get_status(session)
        success = True
    except Exception:
        log.exception('Querying PostgreSQL failed')
    status['pg'] = 'ok' if success else 'error'
    return success


def _add_harvest_status(status, session):
    # by harvester: its sources, those failing and the last success; a
    # failing source does not fail the health check (the last data is read)
    try:
        status['harvest'] = runner.status(session)
    except Exception:
        log.exception('Getting the harvest status failed')
        session.rollback()
        status['harvest'] = None


def _add_es_status(status):
    # an ES failure does not fail the health check: the documents are read from
    # PostgreSQL, only the search is degraded, and every API shares the same ES
    # cluster, so the load balancer would take them all out of its pool
    es_docs = None
    last_es_syncer_run = None
    success = False
    try:
        client = elasticsearch_config['client']
        # one index per document type; '_all' sums the indices behind the
        # pattern (and behind an alias, once reindex_es made the names aliases)
        stats = client.indices.stats(index=index_pattern(), metric='docs')
        es_docs = stats['_all']['total']['docs']['count']
        success = True
    except Exception:
        log.exception('Getting indexed docs count failed')
    status['es'] = 'ok' if success else 'error'
    status['es_indexed_docs'] = es_docs
    if success:
        # the sync progress is kept in the indices (search/sync_status.py); not
        # knowing it does not make the search less available
        try:
            last_es_syncer_run = sync_status.get_last_update()
        except Exception:
            log.exception('Getting the sync progress of the indices failed')
    status['last_es_syncer_run'] = (
        last_es_syncer_run.isoformat() if last_es_syncer_run else ''
    )


def _add_redis_status(status):
    # a Redis failure does not fail the health check
    redis_keys = None
    success = False
    try:
        client = cache_document_detail.backend.writer_client
        redis_keys = client.dbsize()
        success = True
    except Exception:
        log.exception('Getting redis keys failed')
    status['redis'] = 'ok' if success else 'error'
    status['redis_keys'] = redis_keys


def _add_maintenance_mode_status(status):
    maintenance_mode = isfile(MAINTENANCE_FILE)
    if maintenance_mode:
        log.warning(
            f'service is in maintenance mode, remove {MAINTENANCE_FILE} to reenable.'
        )
    status['maintenance_mode'] = maintenance_mode
    return maintenance_mode


# described in the OpenAPI document (see web.openapi)
health.described = True
# its answer (web.responses)
health.response_schema = Health
