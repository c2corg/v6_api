import json
import os
import threading
import time as clock
from datetime import UTC, datetime, time
from unittest import mock
from unittest.mock import call

import anyio
import pytest
import redis
import requests
from anyio import to_thread
from dotenv import load_dotenv
from shapely.geometry import Polygon
from sqlalchemy import text

from c2corg_api.httpexceptions import (
    HTTPBadRequest,
    HTTPInternalServerError,
    HTTPNotFound,
    HTTPServiceUnavailable,
    HTTPTooManyRequests,
    HTTPUnauthorized,
)
from c2corg_api.models.area import Area
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.route import Route
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.schemas.route import route_schema
from c2corg_api.views import navitia, to_json_dict
from c2corg_api.views.navitia import (
    BASE_URL,
    JOB_RETRY_AFTER,
    JOB_TTL,
    MAX_ROUTE_THRESHOLD,
    MAX_RUNNING_JOBS,
    MAX_TRIP_DURATION,
    MAX_WAYPOINT_THRESHOLD,
    MIN_TRIP_DURATION,
    _store_job_progress,
    compute_journey_reachable_routes,
    compute_journey_reachable_waypoints,
    extract_isochrone_params,
    extract_journey_params,
    extract_meta_params,
    get_job_status,
    get_navitia_isochrone,
    handle_navitia_response,
    is_wp_in_isochrone,
    is_wp_journey_reachable,
    navitia_get,
    progress_stream,
    read_result_from_redis,
    redis_client,
    start_job_background,
)

# load .env into os.environ (call once)
load_dotenv()

NAVITIA_GET_PATH = 'c2corg_api.views.navitia.navitia_get'
NAVITIA_REDIS_CLIENT_PATH = 'c2corg_api.views.navitia.redis_client'
NAVITIA_KEY = os.getenv('NAVITIA_API_KEY', 'test-key')

# the budget, as its tests call it (the other tests do not count their calls)
consume_navitia_budget = navitia.consume_navitia_budget


@pytest.fixture(autouse=True)
def _no_navitia_budget():
    with mock.patch('c2corg_api.views.navitia.consume_navitia_budget'):
        yield


def _no_wait():
    """Patch the wait between two reads of a progress stream."""
    return mock.patch(
        'c2corg_api.views.navitia.anyio.sleep', new_callable=mock.AsyncMock
    )


def _events(stream, count=None):
    """Return the events of a progress stream, the first count ones if given."""

    async def read():
        events = []
        async for event in stream:
            events.append(event)
            if len(events) == count:
                break
        await stream.aclose()
        return events

    return anyio.run(read)


def test_journey_missing_required_params(client):
    with mock.patch.dict(os.environ, {'NAVITIA_API_KEY': NAVITIA_KEY}):
        # missing to
        client.get(
            '/navitia/journeys?from=5.0;45.0&datetime=20260116T115100&datetime_represents=departure',
            status=422,
        )
        # missing from
        client.get(
            '/navitia/journeys?to=5.0;45.0&datetime=20260116T115100&datetime_represents=departure',
            status=422,
        )
        # missing datetime
        client.get(
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1&datetime_represents=departure',
            status=422,
        )
        # missing datetime_represents
        client.get(
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1&datetime=20260116T115100',
            status=422,
        )


def test_journey_invalid_coordinate_format(client):
    with mock.patch.dict(os.environ, {'NAVITIA_API_KEY': NAVITIA_KEY}):
        # 200 OK is expected since wrong values for from or to parameter
        # are not considered as bad request but as 404 not found
        # invalid 'from'
        client.get(
            '/navitia/journeys?from=invalid&to=5.1;45.1&datetime=20260116T115100&datetime_represents=departure',
            status=200,
        )
        # invalid 'to'
        client.get(
            '/navitia/journeys?from=5.0;45.0&to=notcoords&datetime=20260116T115100&datetime_represents=departure',
            status=200,
        )


def test_journey_invalid_datetime(client):
    with mock.patch.dict(os.environ, {'NAVITIA_API_KEY': NAVITIA_KEY}):
        # invalid datetime
        # should be status = 500 but
        # conftest mocks every call to return 200 OK.
        client.get(
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1&datetime=invalid&datetime_represents=departure',
            status=200,
        )


def test_journey_invalid_datetime_represents(client):
    with mock.patch.dict(os.environ, {'NAVITIA_API_KEY': NAVITIA_KEY}):
        # invalid datetime_represents
        # should be status = 500 but
        # conftest mocks every call to return 200 OK.
        client.get(
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1&datetime=20260116T115100&datetime_represents=invalid',
            status=200,
        )


def test_journey_missing_api_key(client):
    # ensure NAVITIA_API_KEY not set in env
    with mock.patch.dict(os.environ, {}, clear=True):
        client.get(
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1&datetime=20260116T115100&datetime_represents=departure',
            status=500,
        )


def test_navitia_journey_success(client):
    # datetime parameter is today's date 08:00
    # so that we don't face the datetime out of production error
    dt = datetime.combine(datetime.today().date(), time(hour=8, minute=0, second=0))
    dt_str = dt.strftime('%Y%m%dT%H%M%S')

    with mock.patch.dict(os.environ, {'NAVITIA_API_KEY': NAVITIA_KEY}):
        client.get(
            f'/navitia/journeys?'
            f'from=5.7357819%3B45.1875602&'
            f'to=5.166955054538887%3B45.07757475794273&'
            f'datetime={dt_str}&'
            f'datetime_represents=departure&'
            f'walking_speed=1.12&'
            f'max_walking_duration_to_pt=4464&'
            f'min_nb_journeys=3&',
            status=200,
        )


def test_get_redis_client(settings):
    # the Redis of the settings, not a fixed host and database
    kwargs = redis_client().connection_pool.connection_kwargs
    url = settings['redis.url']
    assert kwargs['host'] == url.split('//')[1].split(':')[0]
    assert kwargs['db'] == int(settings.get('redis.db_jobs', 0))


def test_start_job():
    with mock.patch(NAVITIA_REDIS_CLIENT_PATH) as mock_redis_client:
        mock_r = mock_redis_client.return_value

        result = start_job_background(lambda *_: None, request={'a': 1})

        job_id = result['job_id']

        mock_r.set.assert_any_call(f'job:{job_id}:progress', 0, ex=JOB_TTL)
        mock_r.set.assert_any_call(f'job:{job_id}:status', 'running', ex=JOB_TTL)


def test_running_jobs_are_limited():
    release = threading.Event()
    ended = threading.Semaphore(0)

    def job(*_):
        release.wait(10)
        ended.release()

    with mock.patch(NAVITIA_REDIS_CLIENT_PATH):
        for _ in range(MAX_RUNNING_JOBS):
            start_job_background(job, request=None)
        with pytest.raises(HTTPTooManyRequests) as error:
            start_job_background(job, request=None)
        assert f'retry after {JOB_RETRY_AFTER} seconds' in error.value.detail
        assert error.value.headers['Retry-After'] == str(JOB_RETRY_AFTER)

        # an ended job frees its place
        release.set()
        for _ in range(MAX_RUNNING_JOBS):
            assert ended.acquire(timeout=10)
        deadline = clock.monotonic() + 10
        while True:
            try:
                start_job_background(lambda *_: None, request=None)
                break
            except HTTPTooManyRequests:
                # the threads release their place right after the job
                assert clock.monotonic() < deadline
                clock.sleep(0.01)


def test_failed_start_frees_its_place():
    with mock.patch(NAVITIA_REDIS_CLIENT_PATH, side_effect=RuntimeError('down')):
        for _ in range(MAX_RUNNING_JOBS + 1):
            with pytest.raises(RuntimeError):
                start_job_background(lambda *_: None, request=None)


def test_job_values_expire():
    # in the Redis of the jobs, not a mock
    job_id = start_job_background(lambda *_: None, request={'a': 1})['job_id']
    r = redis_client()
    try:
        for name in ('progress', 'status'):
            assert 0 < r.ttl(f'job:{job_id}:{name}') <= JOB_TTL
    finally:
        r.delete(f'job:{job_id}:progress', f'job:{job_id}:status')


def test_store_job_progress():
    with mock.patch(NAVITIA_REDIS_CLIENT_PATH) as mock_redis_client:
        mock_r = mock_redis_client.return_value
        job_id = 'job-123'

        _store_job_progress(mock_r, job_id, count=5, found=3, not_found=2)

        mock_r.set.assert_any_call(f'job:{job_id}:progress', 5, ex=JOB_TTL)
        mock_r.set.assert_any_call(f'job:{job_id}:found', 3, ex=JOB_TTL)
        mock_r.set.assert_any_call(f'job:{job_id}:not_found', 2, ex=JOB_TTL)

        mock_r.publish.assert_any_call(f'job:{job_id}:events', 'progress:5')
        mock_r.publish.assert_any_call(f'job:{job_id}:events', 'found:3')
        mock_r.publish.assert_any_call(f'job:{job_id}:events', 'not_found:2')


def test_get_job_status():
    r = mock.Mock()
    job_id = 'job-123'

    r.get.return_value = b'running'

    status, payload = get_job_status(r, job_id)

    r.get.assert_called_once_with(f'job:{job_id}:status')
    assert status == 'running'
    assert payload == 'running'


def test_get_job_status_unknown_job():
    r = mock.Mock()
    job_id = 'job-123'

    r.get.return_value = None

    status, payload = get_job_status(r, job_id)

    r.get.assert_called_once_with(f'job:{job_id}:status')
    assert status is None
    assert payload == {'error': 'unknown_job_id'}


def test_read_result_from_redis_unknown_status():
    def error_side_effect(*args, **kwargs):
        if args[0] == f'job:{job_id}:status':
            return b'abcd'

    r = mock.Mock()
    job_id = 'job-123'

    r.get.side_effect = error_side_effect

    response = read_result_from_redis(r, job_id)

    r.get.assert_called_once_with(f'job:{job_id}:status')
    assert response == {'status': 'error', 'message': 'unknown_status'}


def test_read_result_from_redis_job_error():
    def error_side_effect(*args, **kwargs):
        if args[0] == f'job:{job_id}:status':
            return b'error'
        if args[0] == f'job:{job_id}:error':
            return b'fake error message'

    r = mock.Mock()
    job_id = 'job-123'

    r.get.side_effect = error_side_effect

    response = read_result_from_redis(r, job_id)

    r.get.assert_has_calls([call(f'job:{job_id}:status'), call(f'job:{job_id}:error')])
    assert response == {'status': 'error', 'message': 'fake error message'}


def test_read_result_from_redis_unknown_job():
    r = mock.Mock()
    job_id = 'job-123'

    r.get.return_value = None

    with pytest.raises(HTTPNotFound) as error:
        read_result_from_redis(r, job_id)

    r.get.assert_called_once_with(f'job:{job_id}:status')
    assert error.value.detail == 'unknown_job_id'


def test_read_result_from_redis_job_running():
    r = mock.Mock()
    job_id = 'job-123'

    r.get.return_value = b'running'

    response = read_result_from_redis(r, job_id)

    r.get.assert_called_once_with(f'job:{job_id}:status')
    assert response == {'status': 'running'}


def test_read_result_from_redis_job_done_no_data():
    def error_side_effect(*args, **kwargs):
        if args[0] == f'job:{job_id}:status':
            return b'done'
        if args[0] == f'job:{job_id}:result':
            return None

    r = mock.Mock()
    job_id = 'job-123'

    r.get.side_effect = error_side_effect

    response = read_result_from_redis(r, job_id)

    r.get.assert_has_calls([call(f'job:{job_id}:status'), call(f'job:{job_id}:result')])
    assert response == {'status': 'error', 'message': 'missing_result'}


def test_read_result_from_redis_job_done_success():
    def error_side_effect(*args, **kwargs):
        r1 = to_json_dict(Route(activities=['hiking', 'rock_climbing']), route_schema)
        r2 = to_json_dict(
            Route(activities=['slacklining', 'rock_climbing']), route_schema
        )
        routes = [r1, r2]
        if args[0] == f'job:{job_id}:status':
            return b'done'
        if args[0] == f'job:{job_id}:result':
            return json.dumps({'documents': routes, 'total': len(routes)})

    r1 = to_json_dict(Route(activities=['hiking', 'rock_climbing']), route_schema)
    r2 = to_json_dict(Route(activities=['slacklining', 'rock_climbing']), route_schema)
    routes = [r1, r2]

    r = mock.Mock()
    job_id = 'job-123'

    r.get.side_effect = error_side_effect

    response = read_result_from_redis(r, job_id)

    r.get.assert_has_calls([call(f'job:{job_id}:status'), call(f'job:{job_id}:result')])
    assert response == {
        'status': 'done',
        'result': {'documents': routes, 'total': len(routes)},
    }


def test_progress_stream_done():
    r = mock.Mock()

    # Simulate Redis responses in call order
    r.get.side_effect = [
        b'10',  # progress
        b'7',  # found
        b'3',  # not_found
        b'10',  # total
        b'done',  # status → terminates loop
    ]

    with _no_wait():
        first, second = _events(progress_stream(r, job_id='job-123'))

    payload = json.loads(first.decode().replace('data: ', '').strip())

    assert payload == {
        'progress': 10,
        'total': 10,
        'found': 7,
        'not_found': 3,
    }

    assert second == b'event: done\ndata: done\n\n'


def test_progress_stream_init():
    r = mock.Mock()
    r.get.side_effect = [
        None,
        None,
        None,
        None,  # progress fields
        b'running',
    ]

    with _no_wait():
        (output,) = _events(progress_stream(r, job_id='123'), count=1)

    payload = json.loads(output.decode().replace('data: ', '').strip())

    assert payload == {
        'progress': 0,
        'total': 0,
        'found': 0,
        'not_found': 0,
    }


def test_progress_stream_error():
    r = mock.Mock()
    r.get.side_effect = [
        b'5',  # progress
        b'3',  # found
        b'2',  # not_found
        b'10',  # total
        b'error',  # status → terminates loop
        b'{"id": "date_out_of_bounds", "message": "date_out_of_bounds"}',
    ]

    with _no_wait():
        _, second = _events(progress_stream(r, job_id='123'))

    assert second.startswith(b'event: error')
    data = json.loads(second.decode().split('data: ')[1])
    assert data == {'id': 'date_out_of_bounds', 'message': 'date_out_of_bounds'}


def test_progress_stream_error_as_a_plain_message():
    # as stored before the errors were JSON: the stream must not break
    r = mock.Mock()
    r.get.side_effect = [
        None,
        None,
        None,
        None,
        b'error',
        b'Missing filter : area is required',
    ]

    with _no_wait():
        events = _events(progress_stream(r, job_id='123'))

    data = json.loads(events[-1].decode().split('data: ')[1])
    assert data == {
        'id': 'job_error',
        'message': 'Missing filter : area is required',
    }


def test_progress_stream_unknown_job():
    # no status: an unknown job, or one whose values expired
    r = mock.Mock()
    r.get.side_effect = [None, None, None, None, None]

    with _no_wait() as sleep:
        events = _events(progress_stream(r, job_id='123'))

    assert len(events) == 1
    assert events[0].startswith(b'event: error\n')
    data = json.loads(events[0].decode().split('data: ')[1])
    assert data == {'id': 'unknown_job', 'message': 'Unknown job 123'}
    sleep.assert_not_called()


def test_progress_stream_timeout():
    # a job still running after max_duration
    r = mock.Mock()
    r.get.side_effect = lambda key: b'running' if key.endswith(':status') else None

    with _no_wait():
        events = _events(progress_stream(r, job_id='123', max_duration=0))

    assert events[0].startswith(b'data: ')
    data = json.loads(events[-1].decode().split('data: ')[1])
    assert data == {'id': 'timeout', 'message': 'The job takes too long'}


def test_progress_stream_waits_without_a_thread():
    # #2448: between two reads, a stream holds none of the threads of the
    # worker (server.threads), here a single one
    r = mock.Mock()
    r.get.side_effect = lambda key: b'running' if key.endswith(':status') else None

    async def follow():
        async for _ in progress_stream(r, '123', poll_interval=60):
            pass

    async def run():
        to_thread.current_default_thread_limiter().total_tokens = 1
        async with anyio.create_task_group() as streams:
            for _ in range(3):
                streams.start_soon(follow)
            await anyio.sleep(0.1)
            with anyio.fail_after(1):
                answer = await to_thread.run_sync(lambda: 'served')
            streams.cancel_scope.cancel()
        return answer

    assert anyio.run(run) == 'served'


def test_navitia_journeyreachabledocs_start(subtests, client):
    test_cases = [
        ('/navitia/journeyreachableroutes', compute_journey_reachable_routes),
        ('/navitia/journeyreachablewaypoints', compute_journey_reachable_waypoints),
    ]

    for base_url, func in test_cases:
        with subtests.test(base_url=base_url, func=func):
            with mock.patch(
                'c2corg_api.views.navitia.start_job_background'
            ) as mock_start:
                mock_start.return_value = 'job-123'

                # call with any parameters that
                # passes the function validate_journey_params,
                # as the result will anyway be mocked
                response = client.get(
                    (
                        base_url + '/start?'
                        'datetime=20260122T143500&'
                        'datetime_represents=departure&'
                        'from=5.677893899999996%3B45.1929973&'
                        'walking_speed=1.12&'
                        'max_walking_duration_to_pt=4464'
                    ),
                    status=200,
                )
                assert json.loads(response.body.decode()) == 'job-123'
                mock_start.assert_called_once_with(func, mock.ANY)


def test_navitia_journeyreachabledocs_start_missing_params(subtests, client):
    base_urls = [
        '/navitia/journeyreachableroutes',
        '/navitia/journeyreachablewaypoints',
    ]

    for base_url in base_urls:
        with subtests.test(base_url=base_url):
            # missing datetime
            client.get(
                base_url
                + '/start?&datetime_represents=departure&from=5.677893899999996%3B45.1929973&walking_speed=1.12&max_walking_duration_to_pt=4464',  # noqa
                status=422,
            )

            # missing datetime represents
            client.get(
                base_url
                + '/start?datetime=20260122T143500&from=5.677893899999996%3B45.1929973&walking_speed=1.12&max_walking_duration_to_pt=4464',  # noqa
                status=422,
            )

            # missing from
            client.get(
                base_url
                + '/start?datetime=20260122T143500&datetime_represents=departure&walking_speed=1.12&max_walking_duration_to_pt=4464',  # noqa
                status=422,
            )

            # missing walking speed
            client.get(
                base_url
                + '/start?datetime=20260122T143500&datetime_represents=departure&from=5.677893899999996%3B45.1929973&max_walking_duration_to_pt=4464',  # noqa
                status=422,
            )

            # missing max_walking_duration_to_pt
            client.get(
                base_url
                + '/start?datetime=20260122T143500&datetime_represents=departure&from=5.677893899999996%3B45.1929973&walking_speed=1.12',  # noqa
                status=422,
            )


def test_navitia_journeyreachabledocs_progress(subtests, client):
    urls = [
        '/navitia/journeyreachableroutes/progress/job-123',
        '/navitia/journeyreachablewaypoints/progress/job-123',
    ]

    for url in urls:
        with subtests.test(url=url):
            fake_events = [
                b'data: %s\n\n'
                % json.dumps(
                    {'progress': 0, 'total': 10, 'found': 0, 'not_found': 0}
                ).encode('utf-8'),
                b'data: %s\n\n'
                % json.dumps(
                    {'progress': 5, 'total': 10, 'found': 4, 'not_found': 1}
                ).encode('utf-8'),
                b'data: %s\n\n'
                % json.dumps(
                    {'progress': 9, 'total': 10, 'found': 6, 'not_found': 3}
                ).encode('utf-8'),
            ]

            def fake_progress_stream(redis, job_id):
                assert job_id == 'job-123'
                for event in fake_events:
                    yield event

            with (
                mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis,
                mock.patch(
                    'c2corg_api.views.navitia.progress_stream',
                    side_effect=fake_progress_stream,
                ) as mock_progress,
            ):
                mock_redis.return_value = mock.Mock()

                response = client.get(url, status=200)

                # Content type should be SSE
                assert response.content_type == 'text/event-stream'
                body = response.body
                assert body == b''.join(fake_events)

                mock_progress.assert_called_once_with(
                    mock_redis.return_value, 'job-123'
                )


def test_navitia_journeyreachabledocs_result(subtests, client):
    urls = [
        '/navitia/journeyreachableroutes/result/job-123',
        '/navitia/journeyreachablewaypoints/result/job-123',
    ]

    for url in urls:
        with subtests.test(url=url):

            def fake_read_result(redis, job_id):
                assert job_id == 'job-123'
                return {'status': 'error', 'message': 'missing_result'}

            with (
                mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis,
                mock.patch(
                    'c2corg_api.views.navitia.read_result_from_redis',
                    side_effect=fake_read_result,
                ) as mock_read_result,
            ):
                mock_redis.return_value = mock.Mock()

                response = client.get(url, status=200)

                body = response.body
                assert json.loads(body.decode()) == {
                    'status': 'error',
                    'message': 'missing_result',
                }

                mock_read_result.assert_called_once_with(
                    mock_redis.return_value, 'job-123'
                )


def test_navitia_isochronereachableroutes(client):
    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.extract_isochrone_params'
        ) as mock_extract_isochrone_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_route_query_with_waypoints'
        ) as mock_build_query,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch(
            'c2corg_api.views.navitia.collect_waypoints_from_results'
        ) as mock_collect_wp,
        mock.patch('c2corg_api.views.navitia.get_navitia_isochrone') as mock_get_iso,
        mock.patch('c2corg_api.views.navitia.is_wp_in_isochrone') as mock_is_in_iso,
        mock.patch('c2corg_api.views.navitia.to_json_dict') as mock_to_json,
    ):
        # mock meta/isochrone params
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }

        mock_extract_isochrone_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'boundary_duration[]': 3600,  # 1 hour
        }

        mock_query = mock.Mock()
        r1 = Route(document_id='1', activities=['hiking'])
        r2 = Route(document_id='2', activities=['slacklining'])
        results = [
            (r1, [{'document_id': '1'}], [{'document_id': '1'}]),
            (r2, [{'document_id': '1'}], [{'document_id': '2'}]),
        ]
        mock_query.all.return_value = results
        mock_build_query.return_value = (mock_query, len(results))

        mock_collect_areas.return_value = {
            '1': Area(
                document_id='1',
                area_type='range',
                geometry=DocumentGeometry(
                    geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa: E501
                ),
            )
        }
        mock_collect_wp.return_value = [
            Waypoint(document_id='1', waypoint_type='access'),
            Waypoint(document_id='2', waypoint_type='access'),
        ]

        # any polygon
        mock_get_iso.return_value = {
            'isochrones': [
                {
                    'geojson': {
                        'type': 'Polygon',
                        'coordinates': [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
                    }
                }
            ]
        }

        def is_in_iso_side_effect(wp_json, geom):
            if wp_json['document_id'] == '1':
                return True
            return False

        mock_is_in_iso.side_effect = is_in_iso_side_effect

        def to_json_side_effect(obj, schema=None, full=False):
            doc_id = getattr(obj, 'document_id', None)
            return {'document_id': doc_id}

        mock_to_json.side_effect = to_json_side_effect

        result = client.get(
            '/navitia/isochronesreachableroutes?from=5.7357819%3B45.1875602&datetime=20260116T115100&datetime_represents=departure&boundary_duration=3600',
            status=200,
        )

        # parse JSON body
        result_data = json.loads(result.body.decode('utf-8'))

        assert result_data['total'] == 1
        assert result_data['documents'][0]['document_id'] == '1'
        assert result_data['isochron_geom'] == {
            'type': 'Polygon',
            'coordinates': [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
        }


def test_navitia_isochrone_errors_are_http_errors(client):
    # an error answered a 200 with the message as a JSON string, which
    # the UI could not tell from a result
    url = (
        '/navitia/isochronesreachable{}?from=5.73;45.18&datetime=20260116T115100'
        '&datetime_represents=departure&boundary_duration=3600'
    )
    for kind in ('routes', 'waypoints'):
        with mock.patch(
            'c2corg_api.views.navitia.get_navitia_isochrone',
            side_effect=HTTPNotFound('no_solution'),
        ):
            response = client.get(url.format(kind), status=404)
        assert response.json['errors'][0]['description'] == 'no_solution'

        with mock.patch(
            'c2corg_api.views.navitia.get_navitia_isochrone',
            side_effect=RuntimeError('boom'),
        ):
            response = client.get(url.format(kind), status=500)
        assert response.json['errors'][0]['name'] == 'unexpected error'


def test_navitia_isochronereachableroutes_no_result(client):
    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.extract_isochrone_params'
        ) as mock_extract_isochrone_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_route_query_with_waypoints'
        ) as mock_build_query,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch(
            'c2corg_api.views.navitia.collect_waypoints_from_results'
        ) as mock_collect_wp,
        mock.patch('c2corg_api.views.navitia.get_navitia_isochrone') as mock_get_iso,
    ):
        # mock meta/isochrone params
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }

        mock_extract_isochrone_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'boundary_duration[]': 3600,  # 1 hour
        }

        mock_query = mock.Mock()
        r1 = Route(document_id='1', activities=['hiking'])
        r2 = Route(document_id='2', activities=['slacklining'])
        results = [
            (r1, [{'document_id': '1'}], [{'document_id': '1'}]),
            (r2, [{'document_id': '1'}], [{'document_id': '2'}]),
        ]
        mock_query.all.return_value = results
        mock_build_query.return_value = (mock_query, len(results))

        mock_collect_areas.return_value = {
            '1': Area(
                document_id='1',
                area_type='range',
                geometry=DocumentGeometry(
                    geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa: E501
                ),
            )
        }
        mock_collect_wp.return_value = [
            Waypoint(document_id='1', waypoint_type='access'),
            Waypoint(document_id='2', waypoint_type='access'),
        ]

        # any polygon
        mock_get_iso.return_value = {'isochrones': []}

        result = client.get(
            '/navitia/isochronesreachableroutes?from=5.7357819%3B45.1875602&datetime=20260116T115100&datetime_represents=departure&boundary_duration=3600',
            status=200,
        )

        # parse JSON body
        result_data = json.loads(result.body.decode('utf-8'))

        assert result_data['total'] == 0
        assert result_data['isochron_geom'] == ''


def test_navitia_isochronereachablewaypoints(client):
    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.extract_isochrone_params'
        ) as mock_extract_isochrone_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_waypoints_query'
        ) as mock_build_query,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch('c2corg_api.views.navitia.get_navitia_isochrone') as mock_get_iso,
        mock.patch('c2corg_api.views.navitia.is_wp_in_isochrone') as mock_is_in_iso,
        mock.patch('c2corg_api.views.navitia.to_json_dict') as mock_to_json,
    ):
        # mock meta/isochrone params
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }

        mock_extract_isochrone_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'boundary_duration[]': 3600,  # 1 hour
        }

        mock_query = mock.Mock()
        results = [
            (
                Waypoint(document_id='1', waypoint_type='access'),
                [{'document_id': '1'}],
            ),
            (
                Waypoint(document_id='2', waypoint_type='access'),
                [{'document_id': '1'}],
            ),
        ]
        mock_query.all.return_value = results
        mock_build_query.return_value = (mock_query, len(results))

        mock_collect_areas.return_value = {
            '1': Area(
                document_id='1',
                area_type='range',
                geometry=DocumentGeometry(
                    geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa: E501
                ),
            )
        }

        # any polygon
        mock_get_iso.return_value = {
            'isochrones': [
                {
                    'geojson': {
                        'type': 'Polygon',
                        'coordinates': [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
                    }
                }
            ]
        }

        def is_in_iso_side_effect(wp_json, geom):
            if wp_json['document_id'] == '1':
                return True
            return False

        mock_is_in_iso.side_effect = is_in_iso_side_effect

        def to_json_side_effect(obj, schema=None, full=False):
            doc_id = getattr(obj, 'document_id', None)
            return {'document_id': doc_id}

        mock_to_json.side_effect = to_json_side_effect

        result = client.get(
            '/navitia/isochronesreachablewaypoints?from=5.7357819%3B45.1875602&datetime=20260116T115100&datetime_represents=departure&boundary_duration=3600',
            status=200,
        )

        # parse JSON body
        result_data = json.loads(result.body.decode('utf-8'))

        assert result_data['total'] == 1
        assert result_data['documents'][0]['document_id'] == '1'
        assert result_data['isochron_geom'] == {
            'type': 'Polygon',
            'coordinates': [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
        }


def test_navitia_isochronereachablewaypoints_no_result(client):
    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.extract_isochrone_params'
        ) as mock_extract_isochrone_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_waypoints_query'
        ) as mock_build_query,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch('c2corg_api.views.navitia.get_navitia_isochrone') as mock_get_iso,
    ):
        # mock meta/isochrone params
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }

        mock_extract_isochrone_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'boundary_duration[]': 3600,  # 1 hour
        }

        mock_query = mock.Mock()
        results = [
            (
                Waypoint(document_id='1', waypoint_type='access'),
                [{'document_id': '1'}],
            ),
            (
                Waypoint(document_id='2', waypoint_type='access'),
                [{'document_id': '2'}],
            ),
        ]
        mock_query.all.return_value = results
        mock_build_query.return_value = (mock_query, len(results))

        mock_collect_areas.return_value = {
            '1': Area(
                document_id='1',
                area_type='range',
                geometry=DocumentGeometry(
                    geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa: E501
                ),
            )
        }

        # any polygon
        mock_get_iso.return_value = {'isochrones': []}

        result = client.get(
            '/navitia/isochronesreachablewaypoints?from=5.7357819%3B45.1875602&datetime=20260116T115100&datetime_represents=departure&boundary_duration=3600',
            status=200,
        )

        # parse JSON body
        result_data = json.loads(result.body.decode('utf-8'))

        assert result_data['total'] == 0
        assert result_data['isochron_geom'] == ''


def test_compute_journey_reachable_routes():
    job_id = 'job-123'

    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_route_query_with_waypoints'
        ) as mock_build_reachable_route_query_with_waypoints,
        mock.patch(
            'c2corg_api.views.navitia.collect_waypoints_from_results'
        ) as mock_collect_wp,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch(
            'c2corg_api.views.navitia.extract_journey_params'
        ) as mock_extract_journey_params,
        mock.patch(
            'c2corg_api.views.navitia.is_wp_journey_reachable'
        ) as mock_is_reachable,
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
    ):
        # --- setup meta/journey params ---
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }
        mock_extract_journey_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'walking_speed': '1.12',
            'max_walking_duration_to_pt': '4464',
            'to': '5.166955054538887%3B45.07757475794273',
        }

        # --- mock query ---
        mock_query = mock.Mock()
        mock_query.all.return_value = [
            (
                Route(activities=['hiking', 'rock_climbing']),
                [{'document_id': '1'}],
                [{'document_id': '1'}],
            ),
            (
                Route(activities=['hiking']),
                [{'document_id': '1'}],
                [{'document_id': '2'}],
            ),
        ]
        mock_build_reachable_route_query_with_waypoints.return_value = (
            mock_query,
            len(mock_query.all.return_value),
        )

        # --- mock areas / waypoints ---
        mock_collect_areas.return_value = {
            '1': Area(
                document_id='1',
                area_type='range',
                geometry=DocumentGeometry(
                    geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa
                ),
            )
        }

        mock_collect_wp.return_value = [
            Waypoint(waypoint_type='access', document_id='1'),
            Waypoint(waypoint_type='access', document_id='2'),
        ]

        # --- mock Navitia reachability ---
        # Simulate wp1 reachable, wp2 not reachable
        def is_reachable_side_effect(wp_json, journey_params):
            return wp_json['document_id'] == '1'

        mock_is_reachable.side_effect = is_reachable_side_effect

        # --- mock Redis ---
        mock_redis = mock_redis_client.return_value

        # --- call function ---
        request = mock.Mock()
        request.GET = {}
        compute_journey_reachable_routes(job_id, request)

        # --- assertions ---
        # Check total
        mock_redis.set.assert_any_call(f'job:{job_id}:total', 2, ex=JOB_TTL)

        # Check Redis was called with correct job status
        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'done', ex=JOB_TTL)

        # Get the stored result from Redis
        result_json = mock_redis.set.call_args_list
        result_json = next(
            call[0][1] for call in result_json if call[0][0] == f'job:{job_id}:result'
        )
        result_data = json.loads(result_json)
        routes = result_data['documents']

        assert len(routes) == 1
        assert routes[0]['activities'] == ['hiking', 'rock_climbing']


def test_compute_journey_reachable_routes_no_results():
    job_id = 'job-123'

    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_route_query_with_waypoints'
        ) as mock_build_reachable_route_query_with_waypoints,
        mock.patch(
            'c2corg_api.views.navitia.collect_waypoints_from_results'
        ) as mock_collect_wp,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch(
            'c2corg_api.views.navitia.extract_journey_params'
        ) as mock_extract_journey_params,
        mock.patch(
            'c2corg_api.views.navitia.is_wp_journey_reachable'
        ) as mock_is_reachable,  # noqa
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
    ):
        # --- setup meta/journey params ---
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }
        mock_extract_journey_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'walking_speed': '1.12',
            'max_walking_duration_to_pt': '4464',
            'to': '5.166955054538887%3B45.07757475794273',
        }

        # --- mock query ---
        mock_query = mock.Mock()
        mock_query.all.return_value = []

        # --- mock Redis ---
        mock_redis = mock_redis_client.return_value

        mock_build_reachable_route_query_with_waypoints.return_value = (
            mock_query,
            len(mock_query.all.return_value),
        )

        # --- mock areas / waypoints ---
        mock_collect_areas.return_value = {}

        mock_collect_wp.return_value = []

        # --- mock Redis ---
        mock_redis = mock_redis_client.return_value

        # --- call function ---
        request = mock.Mock()
        request.GET = {}
        compute_journey_reachable_routes(job_id, request)

        # --- assertions ---
        # Check total
        mock_redis.set.assert_any_call(f'job:{job_id}:total', 0, ex=JOB_TTL)

        # Check Redis was called with correct job status
        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'done', ex=JOB_TTL)

        # Get the stored result from Redis
        result_json = mock_redis.set.call_args_list
        result_json = next(
            call[0][1] for call in result_json if call[0][0] == f'job:{job_id}:result'
        )
        result_data = json.loads(result_json)
        routes = result_data['documents']

        assert len(routes) == 0


def test_compute_journey_reachable_routes_above_threshold():
    job_id = 'job-123'

    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_route_query_with_waypoints'
        ) as mock_build_reachable_route_query_with_waypoints,
        mock.patch(
            'c2corg_api.views.navitia.collect_waypoints_from_results'
        ) as mock_collect_wp,  # noqa
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,  # noqa
        mock.patch(
            'c2corg_api.views.navitia.extract_journey_params'
        ) as mock_extract_journey_params,
        mock.patch(
            'c2corg_api.views.navitia.is_wp_journey_reachable'
        ) as mock_is_reachable,  # noqa
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
    ):
        # --- setup meta/journey params ---
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }
        mock_extract_journey_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'walking_speed': '1.12',
            'max_walking_duration_to_pt': '4464',
            'to': '5.166955054538887%3B45.07757475794273',
        }

        # --- mock query ---
        mock_query = mock.Mock()
        mock_query.all.return_value = [
            (Route(), [], []) for _ in range(MAX_ROUTE_THRESHOLD + 1)
        ]

        # --- mock Redis ---
        mock_redis = mock_redis_client.return_value

        mock_build_reachable_route_query_with_waypoints.return_value = (
            mock_query,
            len(mock_query.all.return_value),
        )

        request = mock.Mock()
        request.GET = {}

        compute_journey_reachable_routes(job_id, request)

        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'error', ex=JOB_TTL)

        mock_redis.set.assert_any_call(
            f'job:{job_id}:error',
            json.dumps(
                {
                    'id': 'job_error',
                    'message': "Couldn't proceed with computation :"
                    ' Too much routes found.',
                }
            ),
            ex=JOB_TTL,
        )

        # Ensure no result was written
        assert not any(
            call[0][0] == f'job:{job_id}:result'
            for call in mock_redis.set.call_args_list
        )


def test_compute_journey_reachable_waypoints():
    job_id = 'job-123'

    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.extract_journey_params'
        ) as mock_extract_journey_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_waypoints_query'
        ) as mock_build_query,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch(
            'c2corg_api.views.navitia.is_wp_journey_reachable'
        ) as mock_is_reachable,
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
    ):
        # mock meta/journey params
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }
        mock_extract_journey_params.return_value = {
            'from': '5.7357819%3B45.1875602',
            'datetime': '20260116T115100',
            'datetime_represents': 'departure',
            'walking_speed': '1.12',
            'max_walking_duration_to_pt': '4464',
            'to': '5.166955054538887%3B45.07757475794273',
        }

        # mock query results
        mock_query = mock.Mock()
        # list of tuples: (waypoint, areas)
        mock_query.all.return_value = [
            (
                Waypoint(document_id='1', waypoint_type='access'),
                [{'document_id': '1'}],
            ),
            (
                Waypoint(document_id='2', waypoint_type='access'),
                [{'document_id': '1'}],
            ),
        ]
        mock_build_query.return_value = (
            mock_query,
            len(mock_query.all.return_value),
        )

        # mock areas
        mock_collect_areas.return_value = {
            '1': Area(
                document_id='1',
                area_type='range',
                geometry=DocumentGeometry(
                    geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa: E501
                ),
            )
        }

        # mock reachability
        def is_reachable_side_effect(wp_json, journey_params):
            # only first waypoint reachable
            return wp_json['document_id'] == '1'

        mock_is_reachable.side_effect = is_reachable_side_effect

        # mock Redis
        mock_redis = mock_redis_client.return_value

        # call function
        request = mock.Mock()
        request.GET = {'a': '1'}  # single area filter
        compute_journey_reachable_waypoints(job_id, request)

        # assertions
        # total waypoints queried
        mock_redis.set.assert_any_call(f'job:{job_id}:total', 2, ex=JOB_TTL)

        # check final status
        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'done', ex=JOB_TTL)

        # result contains only reachable waypoint
        result_json = next(
            call[0][1]
            for call in mock_redis.set.call_args_list
            if call[0][0] == f'job:{job_id}:result'
        )
        result_data = json.loads(result_json)
        assert result_data['total'] == 1
        assert result_data['documents'][0]['document_id'] == '1'


def test_compute_journey_reachable_waypoints_no_results():
    job_id = 'job-123'

    with (
        mock.patch(
            'c2corg_api.views.navitia.extract_meta_params'
        ) as mock_extract_meta_params,
        mock.patch(
            'c2corg_api.views.navitia.extract_journey_params'
        ) as mock_extract_journey_params,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_waypoints_query'
        ) as mock_build_query,
        mock.patch(
            'c2corg_api.views.navitia.collect_areas_from_results'
        ) as mock_collect_areas,
        mock.patch(
            'c2corg_api.views.navitia.is_wp_journey_reachable'
        ) as mock_is_reachable,  # noqa
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
    ):
        mock_extract_meta_params.return_value = {
            'offset': 0,
            'limit': 100,
            'lang': 'fr',
        }
        mock_extract_journey_params.return_value = {'from': '...', 'to': '...'}

        mock_query = mock.Mock()
        mock_query.all.return_value = []
        mock_build_query.return_value = (mock_query, 0)

        mock_collect_areas.return_value = {}

        mock_redis = mock_redis_client.return_value

        request = mock.Mock()

        # only one area
        request.GET = {'a': '1'}
        compute_journey_reachable_waypoints(job_id, request)

        mock_redis.set.assert_any_call(f'job:{job_id}:total', 0, ex=JOB_TTL)
        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'done', ex=JOB_TTL)

        # result empty
        result_json = next(
            call[0][1]
            for call in mock_redis.set.call_args_list
            if call[0][0] == f'job:{job_id}:result'
        )
        result_data = json.loads(result_json)
        assert result_data['total'] == 0
        assert result_data['documents'] == []


@pytest.mark.usefixtures('db_connection')
def test_compute_journey_reachable_waypoints_none_reachable():
    # no reachable waypoint: the job is done, with no result
    job_id = 'job-123'
    with (
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_waypoints_query',
            return_value=(None, 0),
        ),
        mock.patch('c2corg_api.views.navitia.extract_meta_params'),
        mock.patch('c2corg_api.views.navitia.extract_journey_params'),
    ):
        mock_redis = mock_redis_client.return_value
        request = mock.Mock()
        request.GET = {'a': '14067'}
        compute_journey_reachable_waypoints(job_id, request)

        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'done', ex=JOB_TTL)


def test_compute_journey_reachable_waypoints_missing_area():
    job_id = 'job-123'

    with mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client:
        mock_redis = mock_redis_client.return_value
        request = mock.Mock()
        # no areas
        request.GET = {}
        compute_journey_reachable_waypoints(job_id, request)

        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'error', ex=JOB_TTL)
        mock_redis.set.assert_any_call(
            f'job:{job_id}:error',
            json.dumps(
                {'id': 'job_error', 'message': 'Missing filter : area is required'}
            ),
            ex=JOB_TTL,
        )


def test_compute_journey_reachable_waypoints_multiple_areas():
    job_id = 'job-123'

    with mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client:
        mock_redis = mock_redis_client.return_value
        request = mock.Mock()
        request.GET = {'a': '1,2'}  # multiple areas
        compute_journey_reachable_waypoints(job_id, request)

        mock_redis.set.assert_any_call(f'job:{job_id}:status', 'error', ex=JOB_TTL)
        mock_redis.set.assert_any_call(
            f'job:{job_id}:error',
            json.dumps(
                {'id': 'job_error', 'message': 'Only one filtering area is allowed'}
            ),
            ex=JOB_TTL,
        )


def test_handle_navitia_response_success():
    mock_response = mock.Mock()
    mock_response.status_code = 200
    mock_response.ok = True
    mock_response.json.return_value = {'data': 'some_data'}

    result = handle_navitia_response(mock_response)
    assert result == {'data': 'some_data'}


def test_handle_navitia_response_401():
    mock_response = mock.Mock()
    mock_response.status_code = 401

    with pytest.raises(HTTPUnauthorized):
        handle_navitia_response(mock_response)


def test_handle_navitia_response_400():
    mock_response = mock.Mock()
    mock_response.status_code = 400

    with pytest.raises(HTTPBadRequest):
        handle_navitia_response(mock_response)


def test_handle_navitia_response_404_no_journey():
    mock_response = mock.Mock()
    mock_response.status_code = 404
    mock_response.json.return_value = {'error': {'id': 'no_solution'}}

    with pytest.raises(HTTPNotFound):
        handle_navitia_response(mock_response)


def test_handle_navitia_response_404_other_error():
    mock_response = mock.Mock()
    mock_response.status_code = 404
    mock_response.json.return_value = {'error': {'id': 'unknown_object'}}
    with pytest.raises(HTTPNotFound):
        handle_navitia_response(mock_response)


def test_handle_navitia_response_other_error():
    mock_response = mock.Mock()
    mock_response.status_code = 500
    mock_response.ok = False

    with pytest.raises(HTTPInternalServerError):
        handle_navitia_response(mock_response)


def test_navitia_get_normal_operation():
    with mock.patch('requests.get') as mock_get:
        mock_response = mock.Mock()
        mock_response.status_code = 200
        mock_response.ok = True
        mock_response.json.return_value = {'data': 'some_data'}
        mock_get.return_value = mock_response

        result = navitia_get(BASE_URL)
        assert result == {'data': 'some_data'}


def test_navitia_get_keeps_the_status_of_navitia_errors():
    # an error of Navitia keeps its status (e.g. 404 no_solution), and
    # does not become a 500
    with mock.patch('requests.get') as mock_get:
        mock_response = mock.Mock(status_code=404, ok=False)
        mock_response.json.return_value = {'error': {'id': 'no_solution'}}
        mock_get.return_value = mock_response

        with pytest.raises(HTTPNotFound) as error:
            navitia_get(BASE_URL)
        assert error.value.detail == 'no_solution'


def test_navitia_get_timeout():
    with mock.patch('requests.get') as mock_get:
        mock_get.side_effect = requests.exceptions.Timeout

        with pytest.raises(HTTPInternalServerError):
            navitia_get(BASE_URL)


def test_navitia_get_other_request_exception():
    with mock.patch('requests.get') as mock_get:
        mock_get.side_effect = requests.exceptions.RequestException('An error occurred')

        with pytest.raises(HTTPInternalServerError) as error:
            navitia_get(BASE_URL)
        # the text of the error (URL, query) stays in the logs
        assert error.value.detail == 'navitia_internal_error'


def test_navitia_get_other_exception():
    with mock.patch('requests.get') as mock_get:
        mock_get.side_effect = ValueError('https://api.navitia.io/v1/x?from=1;2')

        with pytest.raises(HTTPInternalServerError) as error:
            navitia_get(BASE_URL)
        assert error.value.detail == 'navitia_internal_error'


def test_job_error_of_an_http_error():
    assert navitia._job_error(HTTPNotFound('date_out_of_bounds')) == {
        'id': 'date_out_of_bounds',
        'message': 'date_out_of_bounds',
    }


def test_job_error_hides_other_exceptions():
    # e.g. a database error, with its SQL
    error = navitia._job_error(RuntimeError('SELECT email FROM users.user'))
    assert error == {'id': 'job_error', 'message': 'unknown error'}


def test_journey_reachable_hides_other_exceptions():
    geom = json.dumps({'type': 'Point', 'coordinates': [700000, 5700000]})
    waypoint = {'geometry': {'geom': geom}}
    with (
        mock.patch.object(navitia, 'get_coverage', return_value=None),
        mock.patch.dict(os.environ, {'NAVITIA_API_KEY': 'key'}),
        mock.patch.object(navitia, 'navitia_get', side_effect=RuntimeError('SQL')),
        pytest.raises(HTTPInternalServerError) as error,
    ):
        navitia.is_wp_journey_reachable(waypoint, {'datetime': '20261204T0800'})
    assert error.value.detail == 'unknown_error'


def test_journey_reachable_keeps_the_navitia_errors():
    geom = json.dumps({'type': 'Point', 'coordinates': [700000, 5700000]})
    waypoint = {'geometry': {'geom': geom}}
    with (
        mock.patch.object(navitia, 'get_coverage', return_value=None),
        mock.patch.dict(os.environ, {'NAVITIA_API_KEY': 'key'}),
        mock.patch.object(
            navitia, 'navitia_get', side_effect=HTTPNotFound('date_out_of_bounds')
        ),
        pytest.raises(HTTPNotFound),
    ):
        navitia.is_wp_journey_reachable(waypoint, {'datetime': '20261204T0800'})


def test_navitia_extract_meta_params_no_lang():
    mock_request = mock.Mock()
    mock_request.validated = {}
    result = extract_meta_params(mock_request)
    assert result == {
        'offset': 0,
        'limit': 2000,
        'lang': None,
    }


def test_navitia_extract_meta_params_with_lang():
    mock_request = mock.Mock()
    mock_request.validated = {
        'limit': 50,
        'lang': 'fr',
    }
    result = extract_meta_params(mock_request)
    assert result == {
        'offset': 0,
        'limit': 2000,
        'lang': 'fr',
    }


def test_navitia_extract_journey_params():
    mock_request = mock.Mock()
    mock_request.params = {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'datetime_represents': 'departure',
        'walking_speed': '1.12',
        'max_walking_duration_to_pt': '4464',
    }
    result = extract_journey_params(mock_request)
    assert result == {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'datetime_represents': 'departure',
        'walking_speed': '1.12',
        'max_walking_duration_to_pt': '4464',
        'to': '',
    }


def test_navitia_extract_isochrone_params_upper_bounded():
    mock_request = mock.Mock()
    mock_request.params = {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration': str(MAX_TRIP_DURATION * 60 + 10000),
        'datetime_represents': 'departure',
    }
    result = extract_isochrone_params(mock_request)
    assert result == {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration[]': MAX_TRIP_DURATION * 60,
        'datetime_represents': 'departure',
    }


def test_navitia_extract_isochrone_params_lower_bounded():
    mock_request = mock.Mock()
    mock_request.params = {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration': str(MIN_TRIP_DURATION * 60 - 10000),
        'datetime_represents': 'departure',
    }
    result = extract_isochrone_params(mock_request)
    assert result == {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration[]': MIN_TRIP_DURATION * 60,
        'datetime_represents': 'departure',
    }


def test_navitia_extract_isochrone_params():
    mock_request = mock.Mock()
    mock_request.params = {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration': str(
            int((MAX_TRIP_DURATION * 60 + MIN_TRIP_DURATION * 60) / 2)
        ),
        'datetime_represents': 'departure',
    }
    result = extract_isochrone_params(mock_request)
    assert result == {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration[]': int(
            (MAX_TRIP_DURATION * 60 + MIN_TRIP_DURATION * 60) / 2
        ),
        'datetime_represents': 'departure',
    }


def test_navitia_extract_isochrone_params_multiple_boundaries():
    mock_request = mock.Mock()
    mock_request.params = {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration': '4000, 8000, 12000',
        'datetime_represents': 'departure',
    }
    # default value is MAX_TRIP_DURATION
    result = extract_isochrone_params(mock_request)
    assert result == {
        'from': '5.1;45.1',
        'datetime': '20260116T115100',
        'boundary_duration[]': MAX_TRIP_DURATION * 60,
        'datetime_represents': 'departure',
    }


def test_is_wp_in_isochrone():
    mock_wp = mock.Mock()
    mock_wp.get.return_value = {
        'geom': json.dumps(
            {'type': 'Point', 'coordinates': [665870.779788, 5653070.161742]}
        )
    }

    # Create a mock isochrone geometry
    isochrone_geom = Polygon([(1.0, 40.0), (1.0, 50.0), (10.0, 50.0), (10.0, 40.0)])

    result = is_wp_in_isochrone(mock_wp, isochrone_geom)

    assert result


def test_is_wp_not_in_isochrone():
    mock_wp = mock.Mock()
    mock_wp.get.return_value = {
        'geom': json.dumps({'type': 'Point', 'coordinates': [0, 0]})
    }

    # Create a mock isochrone geometry
    isochrone_geom = Polygon([(4.0, 24.0), (4.0, 26.0), (6.0, 26.0), (6.0, 24.0)])

    result = is_wp_in_isochrone(mock_wp, isochrone_geom)

    assert not result


def test_get_navitia_isochrone():
    mock_isochrone_params = mock.Mock()
    # lon, lat
    mock_isochrone_params.get.return_value = '5;45'
    with (
        mock.patch('c2corg_api.views.navitia.get_coverage') as mock_get_coverage,
        mock.patch('c2corg_api.views.navitia.navitia_get') as mock_navitia_get,
    ):
        mock_get_coverage.return_value = 'fr-se'
        get_navitia_isochrone(mock_isochrone_params)

        mock_navitia_get.assert_called_once_with(
            BASE_URL + '/coverage/fr-se/isochrones',
            params=mock_isochrone_params,
            headers={'Authorization': NAVITIA_KEY},
        )


@pytest.mark.usefixtures('db_connection')
def test_get_navitia_isochrone_missing_api_key():
    mock_isochrone_params = mock.Mock()
    # lon, lat
    mock_isochrone_params.get.return_value = '5;45'
    with mock.patch.dict(os.environ, {}, clear=True):
        with pytest.raises(HTTPInternalServerError):
            get_navitia_isochrone(mock_isochrone_params)


def test_get_navitia_isochrone_no_source_coverage():
    mock_isochrone_params = mock.Mock()
    # lon, lat
    mock_isochrone_params.get.return_value = '5;45'
    with (
        mock.patch('c2corg_api.views.navitia.get_coverage') as mock_get_coverage,
    ):
        mock_get_coverage.return_value = None
        with pytest.raises(HTTPInternalServerError):
            get_navitia_isochrone(mock_isochrone_params)


def test_is_wp_journey_reachable():
    mock_wp = mock.Mock()
    mock_wp.get.return_value = {
        'geom': json.dumps({'type': 'Point', 'coordinates': [0, 0]})
    }

    mock_journey_params = mock.Mock()
    mock_journey_params = {
        'from': '5.7357819%3B45.1875602',
        'datetime': '20260116T115100',
        'datetime_represents': 'departure',
        'walking_speed': '1.12',
        'max_walking_duration_to_pt': '4464',
        'to': '',
    }

    with (
        mock.patch('c2corg_api.views.navitia.get_coverage') as mock_get_coverage,
        mock.patch('c2corg_api.views.navitia.navitia_get') as mock_navitia_get,
    ):
        mock_get_coverage.return_value = 'fr-se'
        is_wp_journey_reachable(mock_wp, mock_journey_params)

        mock_navitia_get.assert_called_once_with(
            BASE_URL + '/coverage/fr-se/journeys',
            params=mock_journey_params,
            headers={'Authorization': NAVITIA_KEY},
        )


@pytest.mark.usefixtures('db_connection')
def test_is_wp_journey_reachable_missing_api_key():
    mock_wp = mock.Mock()
    mock_wp.get.return_value = {
        'geom': json.dumps({'type': 'Point', 'coordinates': [0, 0]})
    }

    mock_journey_params = mock.Mock()
    mock_journey_params = {
        'from': '5.7357819%3B45.1875602',
        'datetime': '20260116T115100',
        'datetime_represents': 'departure',
        'walking_speed': '1.12',
        'max_walking_duration_to_pt': '4464',
        'to': '',
    }

    with mock.patch.dict(os.environ, {}, clear=True):
        with pytest.raises(HTTPInternalServerError):
            is_wp_journey_reachable(mock_wp, mock_journey_params)


def test_is_wp_journey_reachable_no_destination_coverage():
    mock_wp = mock.Mock()
    mock_wp.get.return_value = {
        'geom': json.dumps({'type': 'Point', 'coordinates': [0, 0]})
    }

    mock_journey_params = mock.Mock()
    mock_journey_params = {
        'from': '5.7357819%3B45.1875602',
        'datetime': '20260116T115100',
        'datetime_represents': 'departure',
        'walking_speed': '1.12',
        'max_walking_duration_to_pt': '4464',
        'to': '',
    }

    with (
        mock.patch('c2corg_api.views.navitia.get_coverage') as mock_get_coverage,
        mock.patch('c2corg_api.views.navitia.navitia_get') as mock_navitia_get,
    ):
        mock_get_coverage.return_value = None
        is_wp_journey_reachable(mock_wp, mock_journey_params)

        mock_navitia_get.assert_called_once_with(
            BASE_URL + '/journeys',
            params=mock_journey_params,
            headers={'Authorization': NAVITIA_KEY},
        )


@pytest.mark.parametrize(
    ('path', 'bucket'),
    [
        (
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1'
            '&datetime=20260116T115100&datetime_represents=departure',
            'navitia',
        ),
        (
            '/navitia/isochronesreachableroutes?from=5.0;45.0'
            '&datetime=20260116T115100&datetime_represents=departure'
            '&boundary_duration=3600',
            'navitia',
        ),
        (
            '/navitia/journeyreachablewaypoints/start?from=5.0;45.0'
            '&datetime=20260116T115100&datetime_represents=departure'
            '&walking_speed=1&max_walking_duration_to_pt=600&a=1',
            'navitia_job',
        ),
    ],
)
def test_navitia_routes_limited_per_client(client, path, bucket):
    # over the limit of its address, a client gets a 429, before any search
    with (
        mock.patch(
            'c2corg_api.web.navitia.navitia_rate_limited', return_value=42
        ) as limited,
        mock.patch('c2corg_api.views.navitia.navitia_get') as mock_get,
        mock.patch('c2corg_api.views.navitia.start_job_background') as start,
    ):
        response = client.get(path, status=429)
    # the seconds until the window of the client ends
    assert response.headers['Retry-After'] == '42'
    assert limited.call_args.args[2] == bucket
    mock_get.assert_not_called()
    start.assert_not_called()


def test_navitia_job_results_not_limited(client):
    # the result and progress of a job make no call to Navitia
    with mock.patch(
        'c2corg_api.web.navitia.navitia_rate_limited', return_value=True
    ) as limited:
        client.get('/navitia/journeyreachableroutes/result/unknown', expect_errors=True)
    limited.assert_not_called()


def test_compute_journey_reachable_waypoints_above_threshold():
    # one call to Navitia per waypoint: too many waypoints, no call
    job_id = 'job-123'
    query = mock.Mock()
    query.all.return_value = [
        (Waypoint(), []) for _ in range(MAX_WAYPOINT_THRESHOLD + 1)
    ]
    with (
        mock.patch('c2corg_api.views.navitia.redis_client') as mock_redis_client,
        mock.patch(
            'c2corg_api.views.navitia.build_reachable_waypoints_query',
            return_value=(query, MAX_WAYPOINT_THRESHOLD + 1),
        ),
        mock.patch('c2corg_api.views.navitia.extract_meta_params'),
        mock.patch('c2corg_api.views.navitia.extract_journey_params'),
        mock.patch('c2corg_api.views.navitia.is_wp_journey_reachable') as reachable,
    ):
        request = mock.Mock()
        request.GET = {'a': '14274'}
        compute_journey_reachable_waypoints(job_id, request)

    mock_redis = mock_redis_client.return_value
    mock_redis.set.assert_any_call(f'job:{job_id}:status', 'error', ex=JOB_TTL)
    mock_redis.set.assert_any_call(
        f'job:{job_id}:error',
        json.dumps(
            {
                'id': 'job_error',
                'message': "Couldn't proceed with computation :"
                ' Too much waypoints found.',
            }
        ),
        ex=JOB_TTL,
    )
    reachable.assert_not_called()


class FakeCounter:
    """In-memory replacement of the redis client counting the Navitia calls."""

    def __init__(self):
        self.data = {}
        self.expires = {}

    def incr(self, key):
        self.data[key] = self.data.get(key, 0) + 1
        return self.data[key]

    def expire(self, key, seconds):
        self.expires[key] = seconds

    def pipeline(self, transaction=True):
        return FakePipeline(self)


class FakePipeline:
    """The commands of a pipeline, run on execute."""

    def __init__(self, counter):
        self.counter = counter
        self.commands = []

    def incr(self, key):
        self.commands.append(lambda: self.counter.incr(key))

    def expire(self, key, seconds):
        self.commands.append(lambda: self.counter.expire(key, seconds))

    def execute(self):
        return [command() for command in self.commands]


BUDGET_CLIENT_PATH = 'c2corg_api.views.navitia._budget_redis_client'


def test_navitia_budget_counts_the_calls():
    counter = FakeCounter()
    with (
        mock.patch(BUDGET_CLIENT_PATH, return_value=counter),
        mock.patch.dict(os.environ, {'NAVITIA_DAILY_BUDGET': '3'}),
    ):
        for _ in range(3):
            consume_navitia_budget()
        with pytest.raises(HTTPServiceUnavailable) as error:
            consume_navitia_budget()

    assert str(error.value) == 'navitia_budget_exceeded'
    (key,) = counter.data
    assert key.startswith('navitia:calls:')
    assert counter.data[key] == 4
    # the counter of the day expires
    assert counter.expires == {key: 2 * 86400}


def test_navitia_budget_logs_each_threshold_once(caplog):
    counter = FakeCounter()
    with (
        mock.patch(BUDGET_CLIENT_PATH, return_value=counter),
        mock.patch.dict(os.environ, {'NAVITIA_DAILY_BUDGET': '5'}),
    ):
        for _ in range(8):
            try:
                consume_navitia_budget()
            except HTTPServiceUnavailable:
                pass

    budget_lines = [r for r in caplog.records if 'NAVITIA_BUDGET' in r.getMessage()]
    assert [r.levelname for r in budget_lines] == ['WARNING', 'ERROR']


def test_navitia_budget_kill_switch():
    counter = FakeCounter()
    with (
        mock.patch(BUDGET_CLIENT_PATH, return_value=counter),
        mock.patch.dict(os.environ, {'NAVITIA_ENABLED': 'false'}),
        pytest.raises(HTTPServiceUnavailable, match='navitia_disabled'),
    ):
        consume_navitia_budget()
    # nothing counted
    assert counter.data == {}


def test_navitia_budget_without_redis_logged_once(caplog, monkeypatch):
    # every call is refused, the outage is logged once per interval
    monkeypatch.setattr(navitia, '_budget_unavailable_logged_at', None)
    broken = mock.Mock()
    broken.pipeline.return_value.execute.side_effect = redis.ConnectionError('down')
    with mock.patch(BUDGET_CLIENT_PATH, return_value=broken):
        for _ in range(3):
            with pytest.raises(HTTPServiceUnavailable):
                consume_navitia_budget()
    budget_lines = [r for r in caplog.records if 'NAVITIA_BUDGET' in r.getMessage()]
    assert len(budget_lines) == 1


def test_navitia_budget_without_redis():
    # the calls that cannot be counted are refused: the cost comes first
    broken = mock.Mock()
    broken.pipeline.return_value.execute.side_effect = redis.ConnectionError('down')
    with (
        mock.patch(BUDGET_CLIENT_PATH, return_value=broken),
        pytest.raises(HTTPServiceUnavailable, match='navitia_budget_unavailable'),
    ):
        consume_navitia_budget()


def test_navitia_get_consumes_the_budget():
    # every call to Navitia goes through the budget, before the request
    with (
        mock.patch(
            'c2corg_api.views.navitia.consume_navitia_budget',
            side_effect=HTTPServiceUnavailable('navitia_budget_exceeded'),
        ),
        mock.patch('c2corg_api.views.navitia.requests.get') as mock_get,
        pytest.raises(HTTPServiceUnavailable),
    ):
        navitia_get(BASE_URL)
    mock_get.assert_not_called()


def test_navitia_budget_answers_503(client):
    with (
        mock.patch(
            'c2corg_api.views.navitia.consume_navitia_budget',
            side_effect=HTTPServiceUnavailable(
                'navitia_budget_exceeded', headers={'Retry-After': '60'}
            ),
        ),
        mock.patch.dict(os.environ, {'NAVITIA_API_KEY': NAVITIA_KEY}),
    ):
        response = client.get(
            '/navitia/journeys?from=5.0;45.0&to=5.1;45.1'
            '&datetime=20260116T115100&datetime_represents=departure',
            status=503,
        )
    assert response.json['errors'][0]['description'] == 'navitia_budget_exceeded'
    assert response.headers['Retry-After'] == '60'


def test_navitia_budget_retry_after_the_end_of_the_day():
    counter = FakeCounter()
    with (
        mock.patch(BUDGET_CLIENT_PATH, return_value=counter),
        mock.patch.dict(os.environ, {'NAVITIA_DAILY_BUDGET': '0'}),
        pytest.raises(HTTPServiceUnavailable) as error,
    ):
        consume_navitia_budget()
    seconds = int(error.value.headers['Retry-After'])
    assert 0 < seconds <= 86400
    before_midnight = datetime(2026, 12, 2, 23, 59, 30, tzinfo=UTC)
    assert navitia._seconds_to_next_day(before_midnight) == 30


def test_navitia_budget_not_a_number(caplog):
    counter = FakeCounter()
    with (
        mock.patch(BUDGET_CLIENT_PATH, return_value=counter),
        mock.patch.dict(os.environ, {'NAVITIA_DAILY_BUDGET': 'lots'}),
    ):
        consume_navitia_budget()
    assert any(
        'NAVITIA_DAILY_BUDGET' in r.getMessage() and r.levelname == 'WARNING'
        for r in caplog.records
    )


def test_waypoint_stops_lookup_counted():
    # the stops of a saved waypoint: each call counted, none made when refused
    import c2corg_api

    with (
        mock.patch(
            'c2corg_api.views.navitia.consume_navitia_budget',
            side_effect=HTTPServiceUnavailable('navitia_budget_exceeded'),
        ),
        mock.patch('requests.get') as mock_get,
        pytest.raises(HTTPServiceUnavailable),
    ):
        c2corg_api._counted_navitia_get('https://api.navitia.io/v1/places/x')
    mock_get.assert_not_called()


def test_waypoint_saved_when_the_budget_is_reached(caplog):
    # the save goes on without the stops
    import c2corg_api

    with mock.patch(
        'c2corg_api._find_public_transports',
        side_effect=HTTPServiceUnavailable('navitia_budget_exceeded'),
    ):
        c2corg_api.process_new_waypoint(None, None, mock.Mock(document_id=42))
    assert any('waypoint 42 not searched' in r.getMessage() for r in caplog.records)


def test_waypoint_keeps_its_stops_when_a_lookup_is_refused():
    # the stops are replaced only once all the calls to Navitia are made
    import c2corg_api

    connection = mock.Mock()
    # document type, waypoint type, coordinates
    connection.execute.return_value.scalar.side_effect = ['w', 'access', '5.0,45.0']
    places = mock.Mock()
    places.json.return_value = {
        'places_nearby': [
            {
                'embedded_type': 'stop_area',
                'id': 'stop_area:1',
                'name': 'Stop',
                'stop_area': {'coord': {'lat': '45.0', 'lon': '5.0'}},
            }
        ]
    }
    stop_info = mock.Mock()
    stop_info.json.return_value = {
        'places': [{'stop_area': {'lines': [{'code': '1', 'name': 'Line'}]}}]
    }
    environ = {
        'NAVITIA_API_KEY': 'a-key',
        'MAX_DISTANCE_WAYPOINT_TO_STOPAREA': '1000',
        'WALKING_SPEED': '1',
        'MAX_STOP_AREA_FOR_1_WAYPOINT': '1',
    }
    with (
        mock.patch.dict(os.environ, environ),
        mock.patch(
            'c2corg_api._counted_navitia_get',
            side_effect=[
                places,
                stop_info,
                HTTPServiceUnavailable('navitia_budget_exceeded'),
            ],
        ),
        mock.patch('c2corg_api.delete_waypoint_stopareas') as delete,
    ):
        c2corg_api.process_new_waypoint(None, connection, mock.Mock(document_id=42))
    delete.assert_not_called()


def test_a_stop_too_far_to_walk_is_not_kept():
    # Navitia answers walks longer than the max duration asked for
    import c2corg_api

    connection = mock.Mock()
    # document type, waypoint type, coordinates
    connection.execute.return_value.scalar.side_effect = ['w', 'access', '5.0,45.0']
    places = mock.Mock()
    places.json.return_value = {
        'places_nearby': [
            {
                'embedded_type': 'stop_area',
                'id': 'stop_area:1',
                'name': 'Stop',
                'stop_area': {'coord': {'lat': '45.0', 'lon': '5.0'}},
            }
        ]
    }
    stop_info = mock.Mock()
    stop_info.json.return_value = {
        'places': [{'stop_area': {'lines': [{'code': '1', 'name': 'Line'}]}}]
    }
    journey = mock.Mock()
    # 1000 m at 1 m/s: 1000 s at most
    journey.json.return_value = {'journeys': [{'duration': 1001}]}
    environ = {
        'NAVITIA_API_KEY': 'a-key',
        'MAX_DISTANCE_WAYPOINT_TO_STOPAREA': '1000',
        'WALKING_SPEED': '1',
        'MAX_STOP_AREA_FOR_1_WAYPOINT': '1',
    }
    with (
        mock.patch.dict(os.environ, environ),
        mock.patch(
            'c2corg_api._counted_navitia_get',
            side_effect=[places, stop_info, journey],
        ),
        mock.patch('c2corg_api.delete_waypoint_stopareas') as delete,
        mock.patch('c2corg_api.link_existing_stop') as link,
    ):
        c2corg_api.process_new_waypoint(None, connection, mock.Mock(document_id=42))
    delete.assert_called_once()
    link.assert_not_called()
    assert not any(
        'INSERT' in str(c.args[0]) for c in connection.execute.call_args_list
    )


def test_a_waypoint_near_a_saved_stop_gets_all_its_lines(session):
    import c2corg_api
    from c2corg_api.models.waypoint import Waypoint, WaypointLocale

    waypoint = Waypoint(waypoint_type='access', elevation=1000)
    waypoint.locales.append(WaypointLocale(lang='fr', title='Parking'))
    session.add(waypoint)
    session.flush()
    connection = session.connection()
    for line in ('Bus 1 - One', 'Bus 2 - Two'):
        connection.execute(
            text(
                """
                INSERT INTO guidebook.stopareas
                    (navitia_id, stoparea_name, line, operator)
                VALUES ('stop_area:shared', 'Stop', :line, 'Network')
                """
            ),
            {'line': line},
        )

    c2corg_api.link_existing_stop(
        connection, 'stop_area:shared', waypoint.document_id, 0.5
    )

    lines = (
        connection.execute(
            text(
                """
            SELECT s.line FROM guidebook.waypoints_stopareas ws
            JOIN guidebook.stopareas s ON s.stoparea_id = ws.stoparea_id
            WHERE ws.waypoint_id = :waypoint_id ORDER BY s.line
            """
            ),
            {'waypoint_id': waypoint.document_id},
        )
        .scalars()
        .all()
    )
    assert lines == ['Bus 1 - One', 'Bus 2 - Two']
