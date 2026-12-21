from types import SimpleNamespace

import pytest
from sqlalchemy import text

from c2corg_api import compute_route_duration
from c2corg_api.models.route import Route
from c2corg_api.scripts.routes import compute_durations


def route(**values):
    fields = {
        'document_id': 1,
        'activities': ['hiking'],
        'route_length': None,
        'height_diff_up': None,
        'height_diff_down': None,
        'height_diff_difficulties': None,
    }
    return SimpleNamespace(**(fields | values))


def test_hiking_duration_din_33466():
    # 10 km, 1000 m up and (missing) 1000 m down: 2 h horizontal, 5.33 h
    # vertical, 5.33 + 2 / 2 hours
    duration = compute_route_duration(route(route_length=10000, height_diff_up=1000))
    assert duration == pytest.approx((1000 / 300 + 1000 / 500 + 1) / 24)


def test_the_shortest_activity_wins_and_incoherent_data_gives_none():
    both = route(
        activities=['hiking', 'mountain_biking'],
        route_length=10000,
        height_diff_up=1000,
    )
    assert compute_route_duration(both) < compute_route_duration(
        route(route_length=10000, height_diff_up=1000)
    )
    # under 30 minutes
    assert compute_route_duration(route(route_length=500)) is None
    # difficulties higher than the whole route
    assert (
        compute_route_duration(
            route(
                activities=['rock_climbing'],
                height_diff_up=100,
                height_diff_difficulties=300,
            )
        )
        is None
    )


def test_command_writes_the_durations_that_change(session):
    saved = Route(activities=['hiking'], route_length=10000, height_diff_up=1000)
    session.add(saved)
    session.flush()
    connection = session.connection()
    connection.execute(
        text(
            'UPDATE guidebook.routes SET calculated_duration = 99 '
            'WHERE document_id = :id'
        ),
        {'id': saved.document_id},
    )

    routes = [
        r
        for r in compute_durations.read_routes(connection)
        if r.document_id == saved.document_id
    ]
    changes = compute_durations.changed_durations(routes)
    compute_durations.save(connection, changes)

    assert list(changes) == [saved.document_id]
    assert connection.execute(
        text(
            'SELECT calculated_duration FROM guidebook.routes WHERE document_id = :id'
        ),
        {'id': saved.document_id},
    ).scalar_one() == pytest.approx((1000 / 300 + 1000 / 500 + 1) / 24)
    # computed again: nothing changes
    assert (
        compute_durations.changed_durations(
            [
                r
                for r in compute_durations.read_routes(connection)
                if r.document_id == saved.document_id
            ]
        )
        == {}
    )


def test_command_keeps_the_duration_of_a_route_saved_meanwhile(session):
    saved = Route(activities=['hiking'], route_length=10000, height_diff_up=1000)
    session.add(saved)
    session.flush()
    connection = session.connection()
    routes = [
        r
        for r in compute_durations.read_routes(connection)
        if r.document_id == saved.document_id
    ]
    stale = {saved.document_id: (0.5, routes[0])}

    # saved by someone between the read and the write: new data, and the
    # duration the API computed from them
    connection.execute(
        text(
            'UPDATE guidebook.routes '
            'SET route_length = 20000, calculated_duration = 0.3 '
            'WHERE document_id = :id'
        ),
        {'id': saved.document_id},
    )
    compute_durations.save(connection, stale)

    assert connection.execute(
        text(
            'SELECT calculated_duration FROM guidebook.routes WHERE document_id = :id'
        ),
        {'id': saved.document_id},
    ).scalar_one() == pytest.approx(0.3)


def test_an_activity_out_of_bounds_is_dropped_not_the_route():
    # mountain biking: 0.46 h, under 30 min; hiking: 1.13 h
    both = route(
        activities=['hiking', 'mountain_biking'], route_length=5000, height_diff_up=50
    )
    assert compute_route_duration(both) == pytest.approx(
        compute_route_duration(route(route_length=5000, height_diff_up=50))
    )
    assert compute_route_duration(both) is not None


def test_the_approach_counts_its_own_elevation_up_and_down():
    climbing = route(
        activities=['rock_climbing'],
        route_length=2000,
        height_diff_up=1000,
        height_diff_down=1000,
        height_diff_difficulties=800,
    )
    # tDiff = 800 / 50 = 16 h; dApp = 200: 200 / 300 + 200 / 500 = 1.07 h
    # vertical, 0.4 h horizontal: tApp = 1.07 + 0.2 = 1.27 h
    t_app = 200 / 300 + 200 / 500 + 0.4 / 2
    assert compute_route_duration(climbing) == pytest.approx((16 + 0.5 * t_app) / 24)
