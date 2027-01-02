"""The import of the archive of Météo-France (jobs.import_meteofrance_archive)."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from c2corg_api.avalanche_bulletins import bra_archive, store
from c2corg_api.avalanche_bulletins.cache import UpstreamError
from c2corg_api.harvest.harvester import Payload
from c2corg_api.jobs import import_meteofrance_archive as job
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
    AvalancheRegionSnow,
)
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.xreport import Xreport
from c2corg_api.tests.avalanche_bulletins.test_store import content

DAY = date(2021, 2, 11)
XML = content('BRA_8_2021.xml')
NAMES = {'BELLEDONNE_20210210142814': XML}


@pytest.fixture
def archive():
    """A fake archive: {name of a file: its content}, and the addresses asked."""
    served, asked = dict(NAMES), []

    def download(url, headers, http):
        asked.append(url)
        if not url.endswith(('/xml/', '/pdf/')):
            found = served[url.rpartition('/')[2].removesuffix('.xml')]
            if isinstance(found, Exception):
                raise found
            return Payload(found)
        day = ''.join(url.split('/')[-5:-2])
        kind = url.split('/')[-2]
        names = [n for n in served if n.rpartition('_')[2].startswith(day)]
        # a day without publication: 404
        return Payload(''.join(f'<a href="/{n}.{kind}">' for n in names).encode())

    with patch.object(job.pyavacore, 'download', download):
        yield served, asked


def run(session, *days, **options):
    return job.run(session, days or (DAY,), pause=0, **options)


def region(session, region_id='FR-08', day=DAY):
    session.expire_all()
    return session.get(AvalancheBulletinRegion, (region_id, day))


def test_import(session, archive):
    count = run(session)
    assert count == {
        'days': 1, 'bulletins': 1, 'skipped': 0, 'empty': 0, 'failed': [],
    }  # fmt: skip
    row = region(session)
    assert (row.max_rating, row.elevation_bound, row.trend) == (3, '2200', 'increasing')
    bulletin = session.get(AvalancheBulletin, row.bulletin)
    assert bulletin.provider == 'meteofrance'
    # more than 18 months old: its snow is stored, then its figures removed
    assert bulletin.compacted_at is not None
    meteofrance = bulletin.caaml['customData']['MeteoFrance']
    assert 'snowCover' not in meteofrance
    assert meteofrance['archive']['pdf'].endswith(
        '/2021/02/10/pdf/BELLEDONNE_20210210142814.pdf'
    )
    snow = session.get(AvalancheRegionSnow, ('FR-08', date(2021, 2, 10)))
    assert (snow.limit_north, snow.limit_south) == (1000, 1200)


def test_again(session, archive):
    served, asked = archive
    run(session)
    asked.clear()
    assert run(session)['skipped'] == 1
    assert asked == []
    # a parser changed: read again, the same row
    before = region(session).bulletin
    served['BELLEDONNE_20210210142814'] = XML.replace(b'RISQUE2="3"', b'RISQUE2="4"')
    assert run(session, replace=True)['bulletins'] == 1
    assert (region(session).max_rating, region(session).bulletin) == (4, before)
    assert session.scalar(select(func.count(AvalancheBulletin.id))) == 1


def test_never_over_a_harvested_day(session, archive):
    served, _ = archive
    # harvested: no address of the archive
    [live] = bra_archive.bulletins(XML, bra_archive.File('', None, '', ''))
    del live['customData']['MeteoFrance']['archive']
    live['dangerRatings'] = [{'mainValue': 'low'}]
    store.save(session, 'meteofrance', 'fr', [live])
    session.commit()
    # published later than the harvested one, and another massif
    amended = XML.replace(b'2021-02-10T14:30:03', b'2021-02-11T07:43:50')
    served['BELLEDONNE_20210211074350'] = amended
    served['CHARTREUSE_20210210150000'] = XML.replace(b'ID="8"', b'ID="7"')
    for replace in (False, True):
        run(session, replace=replace)
        assert region(session).max_rating == 1
        assert region(session, 'FR-07').max_rating == 3
    assert session.scalar(select(func.count(AvalancheBulletin.id))) == 2


def test_amended_the_morning(session, archive):
    served, _ = archive
    served['BELLEDONNE_20210211074350'] = XML.replace(
        b'2021-02-10T14:30:03', b'2021-02-11T07:43:50'
    ).replace(b'RISQUE2="3"', b'RISQUE2="4"')
    assert run(session)['bulletins'] == 2
    assert region(session).max_rating == 4


def test_failures(session, archive):
    served, asked = archive
    # unreadable: the others of the day are stored, the day is told
    served['CHARTREUSE_20210210150000'] = b'<html/>'
    # not answered: nothing of the day is stored, the other days are
    served['BELLEDONNE_20210211150000'] = UpstreamError('down')
    next_day = DAY + timedelta(days=1)
    count = run(session, DAY, next_day)
    assert count['failed'] == [next_day, DAY]
    assert region(session).max_rating == 3
    assert region(session, day=next_day) is None
    assert sum('BELLEDONNE_20210211150000' in url for url in asked) == job.TRIES


def test_draft_of_the_morning(session, archive):
    served, _ = archive
    # published the morning of the 11th, already for the 12th
    served['BELLEDONNE_20210211082054'] = (
        XML.replace(b'2021-02-10T14:30:03', b'2021-02-11T08:20:54')
        .replace(b'2021-02-10T16:00:00', b'2021-02-11T16:00:00')
        .replace(b'2021-02-11T18:00:00', b'2021-02-12T18:00:00')
    )
    count = run(session)
    assert (count['bulletins'], count['failed']) == (1, [])
    assert region(session, day=DAY + timedelta(days=1)) is None


NEXT_DAY = DAY + timedelta(days=1)
# published the 10th for the 11th and the 12th
NOTE = XML.replace(b'DATEVALIDITE="2021-02-11', b'DATEVALIDITE="2021-02-12')
# published the 11th for the 12th
AFTER = (
    XML.replace(b'2021-02-10T14:30:03', b'2021-02-11T15:00:00')
    .replace(b'2021-02-10T16:00:00', b'2021-02-11T16:00:00')
    .replace(b'2021-02-11T18:00:00', b'2021-02-12T18:00:00')
    .replace(b'RISQUE2="3"', b'RISQUE2="4"')
)


def other(xml):
    """The same file for the Chartreuse."""
    return xml.replace(b'ID="8"', b'ID="7"')


def test_note_of_several_days(session, archive):
    served, _ = archive
    served['BELLEDONNE_20210210142814'] = NOTE
    # only the day asked: the other may have a later publication
    run(session)
    assert region(session).max_rating == 3
    assert region(session, day=NEXT_DAY) is None
    # asked alone, two days after its publication
    assert run(session, NEXT_DAY)['bulletins'] == 1
    assert region(session, day=NEXT_DAY).max_rating == 3
    # the same publication, on both days
    assert region(session).bulletin == region(session, day=NEXT_DAY).bulletin
    assert session.scalar(select(func.count(AvalancheBulletin.id))) == 1


def test_note_replaced_by_a_shorter_one(session, archive):
    # as after a change of the parser
    served, _ = archive
    served['BELLEDONNE_20210210142814'] = NOTE
    served['CHARTREUSE_20210211150000'] = other(AFTER)
    run(session, DAY, NEXT_DAY)
    assert region(session, day=NEXT_DAY).max_rating == 3
    served['BELLEDONNE_20210210142814'] = XML
    # a file not read: nothing is removed
    served['CHARTREUSE_20210211150000'] = b'<html/>'
    run(session, NEXT_DAY, replace=True)
    assert region(session, day=NEXT_DAY).max_rating == 3
    assert region(session, 'FR-07', NEXT_DAY).max_rating == 4
    served['CHARTREUSE_20210211150000'] = other(AFTER)
    run(session, DAY, NEXT_DAY, replace=True)
    assert region(session).max_rating == 3
    assert region(session, day=NEXT_DAY) is None
    assert region(session, 'FR-07', NEXT_DAY).max_rating == 4


def test_replaced_without_the_list_of_the_day_before(session, archive):
    served, _ = archive
    run(session)
    # the archive lists nothing for the 10th, and an amendment of another massif
    del served['BELLEDONNE_20210210142814']
    served['CHARTREUSE_20210211074350'] = other(
        XML.replace(b'2021-02-10T14:30:03', b'2021-02-11T07:43:50')
    )
    run(session, replace=True)
    assert region(session, 'FR-07').max_rating == 3
    assert region(session).max_rating == 3


def test_note_not_compacted(session, archive):
    # recent: unchanged when read again for its other day, which is stored
    served, _ = archive
    served['BELLEDONNE_20210210142814'] = NOTE
    with patch.object(store, 'compact'):
        run(session, DAY, NEXT_DAY)
    assert region(session).max_rating == region(session, day=NEXT_DAY).max_rating == 3


def test_note_and_bulletins_of_the_day(session, archive):
    served, _ = archive
    served['BELLEDONNE_20210210142814'] = NOTE
    served['BELLEDONNE_20210211150000'] = AFTER
    served['CHARTREUSE_20210210150000'] = other(XML)
    run(session, DAY, NEXT_DAY)
    assert region(session, day=NEXT_DAY).max_rating == 4
    assert region(session).max_rating == 3
    # not taken as imported because of the note
    assert region(session, 'FR-07').max_rating == 3


def test_note_of_a_harvested_day(session, archive):
    served, _ = archive
    served['BELLEDONNE_20210210142814'] = NOTE
    # the same publication, harvested for its last day only
    [live] = bra_archive.bulletins(NOTE, bra_archive.File('', None, '', ''))
    del live['customData']['MeteoFrance']['archive']
    live['dangerRatings'] = [{'mainValue': 'low'}]
    store.save(session, 'meteofrance', 'fr', [live])
    session.delete(region(session))
    session.commit()
    for replace in (False, True):
        run(session, DAY, NEXT_DAY, replace=replace)
        assert region(session, day=NEXT_DAY).max_rating == 1
        # its first day is imported, its publication kept as harvested
        assert region(session).max_rating == 3
        [stored] = session.scalars(select(AvalancheBulletin))
        assert stored.caaml['dangerRatings'] == [{'mainValue': 'low'}]


def test_days_out_of_the_archive(session, archive):
    _, asked = archive
    days = (date(2016, 3, 10), job.datetime.now(job.CET).date())
    assert run(session, *days)['days'] == 0
    assert asked == []
    # no bulletin in summer
    assert run(session, date(2021, 8, 1))['empty'] == 1


def test_xreport_days(session):
    session.execute(
        job.text(
            """
            INSERT INTO guidebook.avalanche_regions
                (region_id, country, source, geom, geom_simplified)
            SELECT id, left(id, 2), left(id, 2), g, g FROM (VALUES
                ('FR-08', ST_Multi(ST_MakeEnvelope(0, 0, 10, 10, 3857))),
                ('CH-1', ST_Multi(ST_MakeEnvelope(20, 0, 30, 10, 3857)))
            ) AS r(id, g)
            """
        )
    )
    for day, activity, x in (
        (date(2018, 2, 1), 'skitouring', 5),
        (date(2018, 2, 1), 'ice_climbing', 6),
        (date(2018, 2, 2), 'sport_climbing', 5),
        (date(2018, 2, 3), 'skitouring', 25),
    ):
        xreport = Xreport(
            date=day, event_activity=activity, event_type='avalanche', quality='draft'
        )
        xreport.geometry = DocumentGeometry(geom=f'SRID=3857;POINT({x} 5)')
        session.add(xreport)
    session.flush()
    found = job.xreport_days(session, ('skitouring', 'ice_climbing'))
    assert found == [date(2018, 2, 1)]
