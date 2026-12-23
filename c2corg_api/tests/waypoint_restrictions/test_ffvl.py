"""The harvester of the restrictions of the FFVL sites (#2806)."""

import json
from datetime import UTC, datetime
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import select

from c2corg_api.harvest.harvester import Payload
from c2corg_api.models.cache_version import CacheVersion
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.models.waypoint_restriction import WaypointRestriction
from c2corg_api.waypoint_restrictions import ffvl
from c2corg_api.waypoint_restrictions.ffvl import (
    FfvlRestrictionsHarvester,
    file_url,
    parse,
    save,
    suid_of,
)

NOW = datetime(2026, 12, 15, 6, tzinfo=UTC)
FORCLAZ_URL = 'https://federation.ffvl.fr/sites_pratique/voir/1447'


def site(suid, **values):
    return {
        'suid': suid,
        'toponym': f'SITE {suid}',
        'status': 'actif',
        'restrictions': '',
        'warnings': '.',
        'alert_msg': None,
        'last_modification_datetime': '2026-11-16T16:27:04+01:00',
        **values,
    }


def content(*sites):
    return json.dumps(list(sites)).encode()


def waypoint(session, waypoint_type='paragliding_takeoff', url=FORCLAZ_URL):
    document = Waypoint(
        waypoint_type=waypoint_type,
        elevation=1257,
        url=url,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(695375 5751147)'),
    )
    document.locales.append(WaypointLocale(lang='fr', title='Col de la Forclaz'))
    session.add(document)
    session.flush()
    return document


def rows(session):
    return session.scalars(
        select(WaypointRestriction).order_by(WaypointRestriction.waypoint_id)
    ).all()


def cache_version(session, document):
    return session.scalar(
        select(CacheVersion.version).where(
            CacheVersion.document_id == document.document_id
        )
    )


@pytest.fixture
def few_sites(monkeypatch):
    # the tests' files are short
    monkeypatch.setattr(ffvl, 'MIN_SITES', 1)


@pytest.mark.parametrize(
    'url, suid',
    [
        (FORCLAZ_URL, '1447'),
        ('https://federation.ffvl.fr/sites_pratique/voir/1447/', '1447'),
        ('  http://ffvl.fr/sites_pratique/voir/19 ', '19'),
        ('https://intranet.ffvl.fr/terrains?suid=2091', '2091'),
        # the address #2804 names for the url field
        ('https://intranet.ffvl.fr/terrain/1447', '1447'),
        ('https://federation.ffvl.fr/sites_pratique/voir/forclaz', None),
        ('https://ffvl.fr.example/sites_pratique/voir/1447', None),
        ('https://example.org/ffvl.fr/1447', None),
        ('https://cdvl74.fr/', None),
        # malformed (urlsplit raises): no site, not an error of the harvest
        ('https://[ffvl.fr/sites_pratique/voir/1447', None),
        ('', None),
        (None, None),
    ],
)
def test_suid_of(url, suid):
    assert suid_of(url) == suid


def test_sources_and_url():
    harvester = FfvlRestrictionsHarvester()
    assert harvester.sources() == ['terrains']
    assert harvester.host('terrains') == 'www.data.gouv.fr'
    assert harvester.keep_payloads_days == 0


def test_file_url():
    dataset = {
        'resources': [
            {'title': 'terrains.geojson', 'url': 'https://static.example/t.geojson'},
            {'title': 'terrains.json', 'url': 'https://static.example/t.json'},
        ]
    }
    assert file_url(dataset) == 'https://static.example/t.json'
    with pytest.raises(ValueError):
        file_url({'resources': []})


def test_fetch(monkeypatch):
    # no database here: DBSession.get_bind() would create the scoped session
    # the session fixture of the next tests configures
    monkeypatch.setattr(ffvl, 'current_links_sha256', lambda: b'links')
    dataset = Mock(ok=True, status_code=200)
    resource = {'title': 'terrains.json', 'url': 'https://static.example/t.json'}
    dataset.json.return_value = {'resources': [resource]}
    terrains = Mock(ok=True, status_code=200, content=b'[]', headers={})
    with patch.object(ffvl.requests, 'get', side_effect=[dataset, terrains]) as get:
        payload = FfvlRestrictionsHarvester().fetch('terrains', None)
    assert payload.content == b'[]'
    assert [c.args[0] for c in get.call_args_list] == [
        ffvl.DATASET_URL,
        'https://static.example/t.json',
    ]
    assert get.call_args.kwargs['headers']['User-Agent'] == ffvl.USER_AGENT
    # the links are in the digest the runner compares: a changed link is
    # matched again even when the file is the same
    assert payload.links == b'links'
    assert payload.sha256 != Payload(b'[]').sha256


def test_links_sha256(session):
    takeoff = waypoint(session)
    before = ffvl.links_sha256(session)
    assert ffvl.links_sha256(session) == before
    takeoff.url = 'https://federation.ffvl.fr/sites_pratique/voir/1950'
    session.flush()
    assert ffvl.links_sha256(session) != before


def test_parse(few_sites):
    sites = parse(
        content(
            site(1447, alert_msg='  Hélicoptères sous le col  ', restrictions='-'),
            site(19, status='interdit', last_modification_datetime='2026-12-01T10:00'),
            {'toponym': 'no suid'},
        )
    )
    assert set(sites) == {'1447', '19'}
    assert sites['1447'] == {
        'status': 'actif',
        'restrictions': None,
        'warnings': None,
        'alert': 'Hélicoptères sous le col',
        'source_updated_at': datetime.fromisoformat('2026-11-16T16:27:04+01:00'),
    }
    # a time without an offset: UTC
    assert sites['19']['source_updated_at'] == datetime(2026, 12, 1, 10, tzinfo=UTC)


def test_parse_a_broken_file():
    with pytest.raises(ValueError):
        parse(b'<html>')
    # a short file: not the end of the sites
    with pytest.raises(ValueError):
        parse(content(site(1447)))
    with pytest.raises(ValueError):
        parse(b'{"suid": 1447}')


def test_parse_counts_the_sites_read(monkeypatch):
    monkeypatch.setattr(ffvl, 'MIN_SITES', 2)
    # entries without a suid, or twice the same site, are not sites
    with pytest.raises(ValueError):
        parse(content({}, {}, {}))
    with pytest.raises(ValueError):
        parse(content(site(1447), site(1447)))
    assert set(parse(content(site(1447), site(19)))) == {'1447', '19'}


def test_save(session, few_sites):
    takeoff = waypoint(session)
    landing = waypoint(
        session,
        'paragliding_landing',
        'https://federation.ffvl.fr/sites_pratique/voir/1950',
    )
    # neither a site of the file, nor a type the source covers, nor the FFVL
    unknown = waypoint(session, url='https://federation.ffvl.fr/sites_pratique/voir/9')
    summit = waypoint(session, 'summit')
    other = waypoint(session, url='https://cdvl74.fr/forclaz')
    versions = {d.document_id: cache_version(session, d) for d in (takeoff, unknown)}

    sites = parse(
        content(
            site(1447, alert_msg='Hélicoptères', restrictions='Respecter la charte'),
            site(1950, status='non_praticable_temporaire'),
        )
    )
    assert save(session, sites, NOW) is True
    stored = rows(session)
    assert [(r.waypoint_id, r.source, r.source_ref, r.status) for r in stored] == [
        (takeoff.document_id, 'ffvl', '1447', 'actif'),
        (landing.document_id, 'ffvl', '1950', 'non_praticable_temporaire'),
    ]
    assert stored[0].alert == 'Hélicoptères'
    assert stored[0].restrictions == 'Respecter la charte'
    assert stored[0].warnings is None
    assert stored[0].fetched_at == NOW
    # the pages of the changed waypoints only are answered again
    assert cache_version(session, takeoff) == versions[takeoff.document_id] + 1
    assert cache_version(session, unknown) == versions[unknown.document_id]
    assert {summit.document_id, other.document_id}.isdisjoint(
        r.waypoint_id for r in stored
    )

    # the same file again: nothing written
    version = cache_version(session, takeoff)
    later = datetime(2026, 12, 16, 6, tzinfo=UTC)
    assert save(session, sites, later) is False
    assert cache_version(session, takeoff) == version
    assert rows(session)[0].fetched_at == NOW

    # the take-off forbidden, the landing gone from the file
    sites = parse(content(site(1447, status='interdit', alert_msg='Hélicoptères')))
    assert save(session, sites, later) is True
    stored = rows(session)
    assert [(r.waypoint_id, r.status) for r in stored] == [
        (takeoff.document_id, 'interdit')
    ]
    assert stored[0].restrictions is None
    assert stored[0].fetched_at == later
    assert cache_version(session, takeoff) == version + 1

    # the url of the take-off changed for another site
    takeoff.url = 'https://cdvl74.fr/forclaz'
    session.flush()
    assert save(session, sites, later) is True
    assert rows(session) == []


def test_store(session, few_sites):
    takeoff = waypoint(session)
    harvester = FfvlRestrictionsHarvester()
    # an empty answer is a failed download: an error of the source, retried
    with pytest.raises(ValueError):
        harvester.store(session, 'terrains', Payload(b''))
    stored = harvester.store(session, 'terrains', Payload(content(site(1447))))
    assert stored.published
    assert [r.waypoint_id for r in rows(session)] == [takeoff.document_id]


def test_merged_waypoint(session, few_sites):
    takeoff = waypoint(session)
    target = waypoint(session, url=None)
    sites = parse(content(site(1447)))
    save(session, sites, NOW)
    takeoff.redirects_to = target.document_id
    session.flush()
    assert save(session, sites, NOW) is True
    assert rows(session) == []


def test_deleted_with_the_waypoint(session, few_sites):
    takeoff = waypoint(session)
    save(session, parse(content(site(1447))), NOW)
    assert len(rows(session)) == 1
    # ON DELETE CASCADE: the row goes with the waypoint
    session.execute(
        Waypoint.__table__.delete().where(
            Waypoint.__table__.c.document_id == takeoff.document_id
        )
    )
    assert rows(session) == []
