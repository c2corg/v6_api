import datetime

import pytest

from c2corg_api.jobs.route_crowding import refresh_route_crowding
from c2corg_api.models.association import Association
from c2corg_api.models.outing import OUTING_TYPE, Outing
from c2corg_api.models.route import ROUTE_TYPE, Route, RouteLocale

# last year: within the 5 years of the view
YEAR = datetime.date.today().year - 1


def add_route(session):
    route = Route(
        activities=['skitouring'], locales=[RouteLocale(lang='fr', title='Voie')]
    )
    session.add(route)
    session.flush()
    return route


def add_outings(session, route, month, count, frequentation):
    for day in range(1, count + 1):
        date = datetime.date(YEAR, month, day)
        outing = Outing(
            activities=['skitouring'],
            date_start=date,
            date_end=date,
            frequentation=frequentation,
        )
        session.add(outing)
        session.flush()
        session.add(
            Association(
                parent_document_id=route.document_id,
                parent_document_type=ROUTE_TYPE,
                child_document_id=outing.document_id,
                child_document_type=OUTING_TYPE,
            )
        )


@pytest.fixture
def routes(session):
    # crowded in January and February, quiet in March
    crowded = add_route(session)
    add_outings(session, crowded, 1, 10, 'crowded')
    add_outings(session, crowded, 2, 10, 'overcrowded')
    add_outings(session, crowded, 3, 5, 'quiet')
    # quiet all winter
    quiet = add_route(session)
    add_outings(session, quiet, 1, 20, 'quiet')
    # too few outings
    few = add_route(session)
    add_outings(session, few, 1, 5, 'overcrowded')
    session.flush()
    refresh_route_crowding()
    return crowded, quiet, few


def crowding(client, route):
    return client.get(f'/routes/{route.document_id}/crowding').json


def test_months(client, routes):
    crowded, quiet, _ = routes
    body = crowding(client, crowded)
    assert (body['outings'], body['rated']) == (25, 25)
    months = body['months']
    assert [m['month'] for m in months] == [1, 2, 3]
    assert [m['outings'] for m in months] == [10, 10, 5]
    assert all(m['in_season'] for m in months)
    assert [m['frequentation'] for m in months] == [
        {'quiet': 0, 'some': 0, 'crowded': 10, 'overcrowded': 0},
        {'quiet': 0, 'some': 0, 'crowded': 0, 'overcrowded': 10},
        {'quiet': 5, 'some': 0, 'crowded': 0, 'overcrowded': 0},
    ]
    # the quiet route is the least crowded of the skitouring routes
    assert crowding(client, quiet)['rank'] == 0.0
    assert body['rank'] == 1.0


def test_too_few_outings(client, routes):
    _, _, few = routes
    assert crowding(client, few) == {
        'outings': 0,
        'rated': 0,
        'rank': None,
        'months': [],
    }


def test_cached(client, routes):
    crowded, _, _ = routes
    response = client.get(f'/routes/{crowded.document_id}/crowding')
    assert response.headers['Cache-Control'] == 'public, max-age=21600'
