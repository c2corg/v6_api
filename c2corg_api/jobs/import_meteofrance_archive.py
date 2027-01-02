"""Import the past avalanche bulletins of Météo-France from its open archive."""
# scripts/jobs/import_meteofrance_archive.py, see "Import of the past bulletins
# of Météo-France" in docs/harvest.md. By day the bulletins are valid for, a
# transaction each, the latest first, with the functions of the harvest
# (store.save_past). Safe while the harvest runs: a day of a region that has a
# danger not imported from the archive is never written. A day imported is not
# asked again: stopped, run it again. So do the days that failed, unless a part
# of their bulletins was stored: those need --replace.

import logging
import time
from datetime import datetime, timedelta

import requests
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError

from c2corg_api.avalanche_bulletins import bra_archive, pyavacore, store
from c2corg_api.avalanche_bulletins.bra import InvalidBulletin
from c2corg_api.avalanche_bulletins.cache import CET, UpstreamError
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
)

log = logging.getLogger(__name__)

PROVIDER = 'meteofrance'
# seconds between two requests
PAUSE = 0.5
TRIES = 3
# the days between two compactions: the bulletins of more than 18 months
COMPACT_EVERY = 30
NOTE_DAYS = bra_archive.NOTE_DAYS
# the address of an imported bulletin, null for a harvested one
ARCHIVE = AvalancheBulletin.caaml[
    ('customData', 'MeteoFrance', 'archive', 'xml')
].astext


def run(session, days, replace=False, pause=PAUSE, progress=log.info):
    """Import the bulletins valid on `days`: return the counts.

    `replace`: also the days already imported (after a change of the parser),
    never the harvested ones. `failed`: the days not imported, or not whole.
    """
    today = datetime.now(CET).date()
    # the day before is over for the harvest too
    days = sorted({d for d in days if bra_archive.FIRST_DAY <= d < today}, reverse=True)
    archive = _Archive(pause)
    count = {'days': 0, 'bulletins': 0, 'skipped': 0, 'empty': 0, 'failed': []}
    for done, day in enumerate(days, 1):
        try:
            _import(session, archive, day, replace, count, progress)
        except (UpstreamError, OperationalError) as e:
            # the service does not answer, or a deadlock with the harvest
            session.rollback()
            progress(f'{day}: not imported: {e}')
            count['failed'].append(day)
        if done % COMPACT_EVERY == 0:
            store.compact(session)
    store.compact(session)
    return count


def xreport_days(session, activities):
    """Return the days of the xreports of these activities in the French massifs."""
    return session.scalars(
        text(
            """
            SELECT DISTINCT CAST(x.date AS date)
            FROM guidebook.xreports x
            JOIN guidebook.documents d USING (document_id)
            JOIN guidebook.documents_geometries g USING (document_id)
            JOIN guidebook.avalanche_regions r ON ST_Intersects(r.geom, g.geom)
            WHERE r.country = 'FR' AND d.redirects_to IS NULL
              AND CAST(x.event_activity AS text) = ANY(:activities)
              AND x.date IS NOT NULL
            """
        ),
        {'activities': list(activities)},
    ).all()


def _import(session, archive, day, replace, count, progress):
    harvested, imported = _stored(session, day)
    if harvested >= bra_archive.REGION_IDS or (imported and not replace):
        count['skipped'] += 1
        return
    # no transaction open during the downloads
    session.commit()
    files = bra_archive.candidates(
        [archive.files(day - timedelta(days=i + 1)) for i in range(NOTE_DAYS)],
        archive.files(day),
    )
    if not files:
        count['empty'] += 1
        return
    found, bad, read = [], [], set()
    for file in files:
        content = archive.get(file.xml)
        try:
            bulletins = bra_archive.bulletins(content, file)
        except InvalidBulletin as e:
            progress(f'{day}: {file.xml} not read: {e}')
            bad.append(file)
            continue
        read |= {b['regions'][0]['regionID'] for b in bulletins}
        # left out: a draft of the morning, for the day after
        found += [b for b in bulletins if day in _days(b)]
    # read again: the downloads took a while
    harvested, _ = _stored(session, day)
    found = [b for b in found if b['regions'][0]['regionID'] not in harvested]
    if replace and not bad:
        # a bulletin read again may no longer be valid on this day. Only the
        # regions read: a list of the archive may be empty by accident
        _remove_imported(session, day, read)
    for bulletin in found:
        store.save_past(session, PROVIDER, 'fr', bulletin, day, ARCHIVE.is_not(None))
    session.commit()
    regions = {b['regions'][0]['regionID'] for b in found}
    count['days'] += 1
    count['bulletins'] += len(found)
    if bad:
        count['failed'].append(day)
    progress(f'{day}: {len(found)} bulletins of {len(regions)} massifs')


def _days(bulletin):
    """Return the days a bulletin is stored on (several: the notes of spring)."""
    row = store._row(PROVIDER, 'fr', bulletin, None)
    return store.main_dates(row['valid_start'], row['valid_end'], row['main_date'])


def _stored(session, day):
    """Return the French regions harvested, and those imported, for a day."""
    region, bulletin = AvalancheBulletinRegion, AvalancheBulletin
    rows = session.execute(
        select(region.region_id, ARCHIVE)
        .outerjoin(bulletin, region.bulletin == bulletin.id)
        .where(region.main_date == day, region.region_id.in_(bra_archive.REGION_IDS))
    ).all()
    return (
        {region_id for region_id, url in rows if url is None},
        {region_id for region_id, url in rows if url is not None},
    )


def _remove_imported(session, day, region_ids):
    region, bulletin = AvalancheBulletinRegion, AvalancheBulletin
    session.execute(
        delete(region).where(
            region.main_date == day,
            region.region_id.in_(region_ids),
            region.bulletin.in_(select(bulletin.id).where(ARCHIVE.is_not(None))),
        )
    )


class _Archive:
    """The requests to the archive, spaced and tried again."""

    def __init__(self, pause):
        self.pause = pause
        self.listed = {}
        self.http = requests.Session()

    def files(self, day):
        if day not in self.listed:
            pages = [
                self.get(bra_archive.directory(day, kind), missing=b'')
                for kind in ('xml', 'pdf')
            ]
            # a day and those before it are asked at a time
            while len(self.listed) > NOTE_DAYS + 1:
                self.listed.pop(next(iter(self.listed)))
            self.listed[day] = bra_archive.files(
                day, *(page.decode('utf-8', 'replace') for page in pages)
            )
        return self.listed[day]

    def get(self, url, missing=None):
        for attempt in range(1, TRIES + 1):
            time.sleep(self.pause * attempt**2)
            try:
                content = pyavacore.download(url, {}, self.http).content
            except UpstreamError:
                # a download out of time may still hold the connection
                self.http = requests.Session()
                if attempt == TRIES:
                    raise
                continue
            if content:
                return content
            # 404: no publication that day, but a file that is listed exists
            if missing is not None:
                return missing
            raise UpstreamError(f'{url} is empty')
        raise AssertionError('unreachable')
