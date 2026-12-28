"""The backfill of the snow figures and the trend (jobs.backfill_avalanche_days)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update

from c2corg_api.avalanche_bulletins import store
from c2corg_api.jobs import backfill_avalanche_days
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletinRegion,
    AvalancheRegionSnow,
)
from c2corg_api.tests.avalanche_bulletins.test_store import bra, later
from c2corg_api.tests.avalanche_bulletins.test_weather import slf

SNOW = (
    'region_id',
    'day',
    'region_keys',
    'new_snow',
    'new_snow_forecast',
    'new_snow_publication_time',
    'depth',
    'limit_north',
    'limit_south',
    'cover_publication_time',
)


def snow(session):
    session.expire_all()
    table = AvalancheRegionSnow.__table__
    query = select(*(table.c[name] for name in SNOW)).order_by(
        table.c.region_id, table.c.day
    )
    return session.execute(query).all()


def trends(session):
    session.expire_all()
    region = AvalancheBulletinRegion
    query = select(region.region_id, region.main_date, region.trend).order_by(
        region.region_id, region.main_date
    )
    return session.execute(query).all()


def stamps(session):
    session.expire_all()
    return [
        sorted(session.scalars(select(model.updated_at)))
        for model in (AvalancheRegionSnow, AvalancheBulletinRegion)
    ]


def forget(session):
    """Leave the database as before the migration: no figures, no trend."""
    session.execute(delete(AvalancheRegionSnow))
    session.execute(update(AvalancheBulletinRegion).values(trend=None))
    session.commit()


def test_backfill_as_the_harvest(session):
    # publications of several days, and of a day corrected by a later one
    store.save(session, 'meteofrance', 'fr', later(bra(3), -24))
    store.save(session, 'meteofrance', 'fr', bra(3))
    store.save(session, 'meteofrance', 'fr', bra(6))
    store.save(session, 'CH', 'fr', slf())
    session.commit()
    expected = snow(session), trends(session)
    assert any(row.trend for row in expected[1])
    forget(session)
    lines = []
    counts = backfill_avalanche_days.backfill(session, batch=2, progress=lines.append)
    assert (snow(session), trends(session)) == expected
    assert counts == {'bulletins': 3, 'periods': 6, 'trends': 2}
    assert lines
    # again: nothing changes, the cache versions neither
    before = stamps(session)
    assert backfill_avalanche_days.backfill(session)['trends'] == 0
    assert (snow(session), trends(session), stamps(session)) == (*expected, before)


def test_backfill_keeps_the_newer_figures(session):
    # figures the harvest wrote since: a later publication wins
    store.save(session, 'meteofrance', 'fr', bra(3))
    session.commit()
    newer = datetime.now(UTC) + timedelta(days=1)
    session.execute(
        update(AvalancheRegionSnow)
        .where(AvalancheRegionSnow.cover_publication_time.is_not(None))
        .values(limit_north=100, cover_publication_time=newer)
    )
    session.commit()
    backfill_avalanche_days.backfill(session)
    session.expire_all()
    found = session.scalars(select(AvalancheRegionSnow.limit_north)).all()
    assert set(found) == {100, None}


def test_backfill_without_bulletin(session):
    store.save(session, 'meteofrance', 'fr', later(bra(3), -24 * 30))
    store.save(session, 'meteofrance', 'fr', later(bra(3), -24 * 30 + 1))
    store.prune_superseded(session)
    # the row of a pruned bulletin keeps a null trend
    session.execute(update(AvalancheBulletinRegion).values(bulletin=None, trend=None))
    session.commit()
    assert backfill_avalanche_days.backfill(session)['trends'] == 0
    assert [row.trend for row in trends(session)] == [None]
