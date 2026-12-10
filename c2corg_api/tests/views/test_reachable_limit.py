import pytest

from c2corg_api.views import route as route_views
from c2corg_api.views import waypoint as waypoint_views
from c2corg_api.views.document import LIMIT_DEFAULT, LIMIT_MAX


@pytest.fixture
def pages(monkeypatch):
    """Record the pages the reachable routes and waypoints ask for."""
    pages = []

    def build(params, meta_params, **kwargs):
        pages.append(meta_params)
        return None, 0

    monkeypatch.setattr(route_views, 'build_reachable_route_query', build)
    monkeypatch.setattr(waypoint_views, 'build_reachable_waypoints_query', build)
    return pages


@pytest.mark.parametrize('url', ['/reachableroutes', '/reachablewaypoints'])
@pytest.mark.parametrize(
    ('limit', 'expected'),
    [
        (None, LIMIT_DEFAULT),
        (100, 100),
        (LIMIT_MAX, LIMIT_MAX),
        (LIMIT_MAX + 1, LIMIT_MAX),
        (1_000_000, LIMIT_MAX),
    ],
)
def test_limit_capped(client, pages, url, limit, expected):
    params = {} if limit is None else {'limit': limit}
    body = client.get(url, params=params, status=200).json
    assert body == {'documents': [], 'total': 0}
    assert pages[-1]['limit'] == expected
