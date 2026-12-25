import pytest
from sqlalchemy import event, text

from c2corg_api.models.association import Association
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.route import Route
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.scripts.routes import compute_ratings as command
from c2corg_api.views.route import update_pt_rating


@pytest.fixture
def add(session):
    def _add(document):
        session.add(document)
        session.flush()
        return document

    return _add


@pytest.fixture
def access(add):
    def _access(rating, x=0):
        return add(
            Waypoint(
                waypoint_type='access',
                elevation=1000,
                public_transportation_rating=rating,
                geometry=DocumentGeometry(geom=f'SRID=3857;POINT({x} 0)'),
            )
        )

    return _access


@pytest.fixture
def route(add):
    def _route(*accesses, rating=None, activity='hiking', route_type='return_same_way'):
        route = add(
            Route(
                activities=[activity],
                route_types=[route_type],
                public_transportation_rating=rating,
            )
        )
        for access in accesses:
            add(Association.create(access, route))
        return route

    return _route


def _rating(session, route_id):
    return session.execute(
        text(
            'SELECT public_transportation_rating FROM guidebook.routes '
            'WHERE document_id = :id'
        ),
        {'id': route_id},
    ).scalar_one()


def test_ratings(session, access, route):
    good, poor, no = access('good service'), access('poor service', 1), access(None, 9)
    expected = {
        route(good): 'good service',
        # the best of the accesses, or the worst end of a traverse
        route(good, poor, rating='no service'): 'good service',
        route(good, poor, route_type='traverse'): 'poor service',
        route(good, poor, no, route_type='traverse'): 'unknown service',
        # its access was unlinked
        route(rating='good service'): 'unknown service',
        # up to date
        route(poor, rating='poor service'): 'poor service',
        # not shown
        route(good, activity='slacklining'): None,
    }
    ids = {r.document_id: rating for r, rating in expected.items()}

    # in several batches
    _, skipped, changes = command.compute_ratings(session, batch_size=2)

    assert skipped == 0
    rows = session.execute(
        text(
            'SELECT document_id, public_transportation_rating FROM guidebook.routes '
            'WHERE document_id = ANY(:ids)'
        ),
        {'ids': list(ids)},
    )
    assert dict(rows.all()) == ids
    assert changes['no service', 'good service'] == 1
    assert changes['good service', 'unknown service'] == 1
    # computed again: nothing changes
    assert command.compute_ratings(session)[2].total() == 0


def test_same_rating_as_the_api(session, access, route):
    accesses = [access('good service'), access('no service', 5), access(None, 9)]
    route_ids = [
        route(*accesses[:count], route_type=route_type).document_id
        for route_type in ('loop', 'return_same_way', 'traverse', 'raid')
        for count in range(4)
    ]
    command.compute_ratings(session)
    ratings = [_rating(session, route_id) for route_id in route_ids]

    for route_id in route_ids:
        update_pt_rating(session.get(Route, route_id))
    assert [_rating(session, route_id) for route_id in route_ids] == ratings
    assert len(set(ratings)) == 3


def test_access_child_of_the_route(session, access, add, route):
    saved = route()
    add(Association.create(saved, access('good service')))
    route_id = saved.document_id
    command.compute_ratings(session)
    assert _rating(session, route_id) == 'good service'


def test_dry_run(session, access, route):
    route_id = route(access('good service')).document_id
    read, _, changes = command.compute_ratings(session, dry_run=True)
    assert read >= 1
    assert changes[None, 'good service'] == 1
    assert _rating(session, route_id) is None


def test_redirected_route_is_left_out(session, access, route):
    merged, target = route(access('good service')), route()
    merged.redirects_to = target.document_id
    session.flush()
    route_id = merged.document_id
    command.compute_ratings(session)
    assert _rating(session, route_id) is None


def test_route_being_saved_is_skipped(session, monkeypatch, access, route):
    saved = route(access('good service')).document_id
    other = route(access('poor service')).document_id
    monkeypatch.setattr(command, '_lock', lambda _, ids: [i for i in ids if i != saved])
    _, skipped, _ = command.compute_ratings(session)
    assert skipped == 1
    assert _rating(session, saved) is None
    assert _rating(session, other) == 'poor service'


def test_route_locked_before_its_accesses_are_read(
    session, db_connection, access, route
):
    """Of two accesses linked at the same time, the second rating sees both."""
    saved = route(access('good service'))
    statements = []

    def record(_conn, _cursor, statement, *_):
        statements.append(statement)

    event.listen(db_connection, 'before_cursor_execute', record)
    try:
        update_pt_rating(saved)
    finally:
        event.remove(db_connection, 'before_cursor_execute', record)

    lock, read = (
        next(i for i, statement in enumerate(statements) if part in statement)
        for part in ('FOR NO KEY UPDATE', 'guidebook.associations')
    )
    assert lock < read
