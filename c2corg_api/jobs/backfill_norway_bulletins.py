"""Rebuild the Norwegian bulletins hidden by the unrated days of NVE."""
# TEMPORARY: run once after deploying the parser which leaves those days out
# (scripts/jobs/backfill_norway_bulletins.py), then delete with its script.
# First the stored placeholders are deleted, the forecasts they hid coming
# back; then NVE is asked the past days again, for those already pruned
# (pyavacore.prune_superseded: the placeholder was the newer publication).
# Idempotent, and never deletes a forecast. No migration: it would run while
# the previous version still harvests (docs/harvest.md).

import logging
import time
from datetime import date, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.exc import OperationalError

from c2corg_api.avalanche_bulletins import pyavacore, store
from c2corg_api.avalanche_bulletins.cache import UpstreamError
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
)
from c2corg_api.models.harvest import HarvestSource

log = logging.getLogger(__name__)

# Norway is harvested since (c2corg/v6_api#2994)
SINCE = date(2026, 12, 17)
# seconds between two requests to NVE
PAUSE = 1.0


def backfill(
    session,
    since=SINCE,
    until=None,
    regions=None,
    pause=PAUSE,
    progress=log.info,
):
    """Rebuild them: return the days removed, the regions and bulletins read.

    `failed`: the regions NVE gave nothing for, or not stored: run again.
    """
    feed = pyavacore.FEEDS['NO']
    until = until or datetime.now(pyavacore.OSLO).date() + timedelta(days=2)
    regions = regions or feed.keys
    # before any request: done even for the regions whose request fails
    removed = _remove_placeholders(session)
    progress(f'{removed} unrated days removed')
    count, failed = 0, []
    for i, region_id in enumerate(regions):
        if i:
            time.sleep(pause)
        try:
            url = f'{feed.url_for(region_id)}{since}/{until}'
            payload = pyavacore.download(url, {})
            found = []
            if payload.content:
                found = pyavacore.bulletins(feed, region_id, payload.content)
        except UpstreamError as e:
            progress(f'{region_id}: {e}')
            failed.append(region_id)
            continue
        if not found:
            progress(f'{region_id}: no forecast from NVE')
            failed.append(region_id)
            continue
        try:
            _store(session, feed, region_id, found)
        except OperationalError as e:
            # a deadlock with the harvest, for instance
            session.rollback()
            progress(f'{region_id}: not stored: {e}')
            failed.append(region_id)
            continue
        count += len(found)
        progress(f'{region_id}: {len(found)} bulletins read')
    return {
        'removed': removed,
        'regions': len(regions),
        'bulletins': count,
        'failed': failed,
    }


def _remove_placeholders(session):
    # a stored placeholder has no rating and is published at the start of its
    # own day; a rated forecast is never deleted, whatever its times.
    # Bulletins first, then days: the order of store.save
    bulletin, region = AvalancheBulletin, AvalancheBulletinRegion
    session.execute(
        delete(bulletin).where(
            bulletin.provider == 'NO',
            bulletin.publication_time == bulletin.valid_start,
            # level 0 of NVE, as pyAvaCore rates it
            bulletin.caaml[('dangerRatings', '0', 'mainValue')].astext == 'no_snow',
        )
    )
    days = session.execute(
        delete(region)
        .where(
            region.region_id.like('NO-%'),
            region.publication_time == region.valid_start,
            region.max_rating.is_(None),
        )
        .returning(region.region_id, region.main_date)
    ).all()
    for region_id, day in days:
        # the forecast the placeholder hid, if not pruned. store.save would
        # not write its day again: the bulletin is unchanged
        store._restore_region(session, region_id, day, 0)
    session.commit()
    return len(days)


def _store(session, feed, region_id, found):
    harvester = pyavacore.PyAvaCoreHarvester()
    source_id = harvester.source_id(f'{feed.id}:{region_id}')
    # none before the first harvest (a foreign key)
    if session.get(HarvestSource, source_id) is None:
        source_id = None
    store.save(session, feed.id, feed.lang, found, source_id)
    session.commit()
