"""The restrictions in the answer of GET /waypoints/{id} (#2806)."""

from datetime import UTC, datetime

from c2corg_api.models.cache_version import update_cache_version
from c2corg_api.models.waypoint_restriction import WaypointRestriction
from c2corg_api.tests.waypoint_restrictions.test_ffvl import waypoint

NOW = datetime(2026, 12, 15, 6, tzinfo=UTC)


def test_a_takeoff_with_restrictions(client, session):
    takeoff = waypoint(session)
    session.add(
        WaypointRestriction(
            waypoint_id=takeoff.document_id,
            source='ffvl',
            source_ref='1447',
            status='non_praticable_temporaire',
            alert='Hélicoptères sous le col',
            source_updated_at=datetime(2026, 11, 16, 15, 27, 4, tzinfo=UTC),
            fetched_at=NOW,
        )
    )
    session.flush()
    update_cache_version(takeoff)

    body = client.get(f'/waypoints/{takeoff.document_id}', status=200).json
    [restriction] = body['restrictions']
    # ISO 8601, in the time zone of the database session
    times = {
        key: datetime.fromisoformat(restriction.pop(key))
        for key in ('source_updated_at', 'fetched_at')
    }
    assert times == {
        'source_updated_at': datetime(2026, 11, 16, 15, 27, 4, tzinfo=UTC),
        'fetched_at': NOW,
    }
    assert restriction == {
        'source': 'ffvl',
        'source_ref': '1447',
        'status': 'non_praticable_temporaire',
        'restrictions': None,
        'warnings': None,
        'alert': 'Hélicoptères sous le col',
    }
    # cooked too
    body = client.get(f'/waypoints/{takeoff.document_id}?cook=fr', status=200).json
    assert body['restrictions'][0]['status'] == 'non_praticable_temporaire'
    # read-only: not in the editing view
    body = client.get(f'/waypoints/{takeoff.document_id}?e=1', status=200).json
    assert 'restrictions' not in body


def test_a_takeoff_without_restrictions(client, session):
    takeoff = waypoint(session)
    body = client.get(f'/waypoints/{takeoff.document_id}', status=200).json
    assert body['restrictions'] == []


def test_other_waypoint_types(client, session):
    summit = waypoint(session, 'summit')
    body = client.get(f'/waypoints/{summit.document_id}', status=200).json
    assert 'restrictions' not in body
