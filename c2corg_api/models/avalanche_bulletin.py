from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.sql.functions import func

from c2corg_api.models import Base, schema


class AvalancheBulletin(Base):
    """A CAAML v6 bulletin of an avalanche service, as harvested."""

    # One row by publication and language, updated only when a service
    # changes a publication without changing its time. The publications
    # superseded the same day are pruned after a week (see
    # avalanche_bulletins.store.prune_superseded), the bulky customData
    # removed after 18 months (store.compact). The weather of SLF
    # (customData.CH.weather) is stored apart (models.region_weather).

    __tablename__ = 'avalanche_bulletins'

    id = Column(BigInteger, primary_key=True)
    # 'meteofrance', or the id of the EAWS service ('CH', 'IT-23')
    provider = Column(Text, nullable=False)
    bulletin_id = Column(Text, nullable=False)
    lang = Column(Text, nullable=False)
    publication_time = Column(DateTime(timezone=True), nullable=False)
    valid_start = Column(DateTime(timezone=True), nullable=False)
    valid_end = Column(DateTime(timezone=True), nullable=False)
    # the day it is valid for (cache.main_date)
    main_date = Column(Date, nullable=False)
    region_ids = Column(ARRAY(Text), nullable=False)
    # the regions and all the regions holding them, to find the bulletins of
    # a region with the GIN index (avalanche_bulletins.region_ids.region_keys)
    region_keys = Column(ARRAY(Text), nullable=False)
    caaml = Column(JSONB, nullable=False)
    source_id = Column(
        Text, ForeignKey(schema + '.harvest_sources.id', ondelete='SET NULL')
    )
    # the last insert or change (store.save): in the key of the cache
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # when its bulky customData were removed, after 18 months (store.compact)
    compacted_at = Column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint(
            'provider',
            'bulletin_id',
            'lang',
            'publication_time',
            name='uq_avalanche_bulletins_publication',
        ),
        Index(
            'ix_guidebook_avalanche_bulletins_region_keys',
            'region_keys',
            postgresql_using='gin',
        ),
        Index('ix_guidebook_avalanche_bulletins_main_date', 'main_date'),
        Index('ix_guidebook_avalanche_bulletins_source_id', 'source_id'),
        # the rows left to compact
        Index(
            'ix_guidebook_avalanche_bulletins_not_compacted',
            'main_date',
            postgresql_where=text('compacted_at IS NULL'),
        ),
        {'schema': schema},
    )


class AvalancheBulletinRegion(Base):
    """The danger of a region on a day, from its latest bulletin of the day."""

    # Kept forever, for the history of the danger (a few hundreds of rows a
    # day). The ratings from 1 (low) to 5 (very high), null without one.

    __tablename__ = 'avalanche_bulletin_regions'

    region_id = Column(Text, primary_key=True)
    main_date = Column(Date, primary_key=True)
    # the region and the regions holding it (region_ids.region_keys)
    region_keys = Column(ARRAY(Text), nullable=False)
    bulletin = Column(
        BigInteger,
        ForeignKey(schema + '.avalanche_bulletins.id', ondelete='SET NULL'),
    )
    # the validity of the bulletin this day is from (store._save_region); null
    # for the rows a pruned bulletin left without one to backfill from (never
    # written by store.save: only a migration backfill can leave them so)
    valid_start = Column(DateTime(timezone=True))
    valid_end = Column(DateTime(timezone=True))
    max_rating = Column(SmallInteger)
    # below and above elevation_bound (meters or 'treeline') when the
    # ratings have one bound, both the rating of the day without; null with
    # more bounds: see bands
    rating_low = Column(SmallInteger)
    rating_high = Column(SmallInteger)
    elevation_bound = Column(Text)
    # all the ratings, as given: [{lower, upper, rating, period}]
    bands = Column(JSONB, nullable=False)
    problems = Column(ARRAY(Text), nullable=False)
    aspects = Column(ARRAY(Text), nullable=False)
    # how the danger evolves after this day (store.day_trend): 'decreasing',
    # 'steady', 'increasing', null without and on the days of a bulletin of
    # several days but its last one
    trend = Column(Text)
    publication_time = Column(DateTime(timezone=True), nullable=False)
    # the last change: in the key of the cache (days.version)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index(
            'ix_guidebook_avalanche_bulletin_regions_region_keys',
            'region_keys',
            postgresql_using='gin',
        ),
        Index('ix_guidebook_avalanche_bulletin_regions_bulletin', 'bulletin'),
        # with region_keys (GIN), the days of a period
        Index('ix_guidebook_avalanche_bulletin_regions_main_date', 'main_date'),
        {'schema': schema},
    )


class AvalancheRegionSnow(Base):
    """The snow of a region on a day, as figures, from its bulletins."""

    # Kept forever, as the danger. The day is the one the snow fell or was
    # measured, not the day a bulletin is valid for. Two independent groups
    # (avalanche_bulletins.snow), each with the time of its publication, null
    # without the group: the new snow, and the depth with the limits of the
    # snow cover. Centimetres and meters.

    __tablename__ = 'avalanche_region_snow'

    region_id = Column(Text, primary_key=True)
    day = Column(Date, primary_key=True)
    # the region and the regions holding it (region_ids.region_keys)
    region_keys = Column(ARRAY(Text), nullable=False)
    # [{elevation, min, max}], by ascending elevation
    new_snow = Column(JSONB(none_as_null=True))
    # the day was not over, or not yet reported, when published
    new_snow_forecast = Column(Boolean)
    new_snow_publication_time = Column(DateTime(timezone=True))
    # [{elevation, north, south}], by ascending elevation
    depth = Column(JSONB(none_as_null=True))
    # the lower limit of the continuous snow cover
    limit_north = Column(SmallInteger)
    limit_south = Column(SmallInteger)
    cover_publication_time = Column(DateTime(timezone=True))
    # the last change of the figures: in the key of the cache (days.version)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index(
            'ix_guidebook_avalanche_region_snow_region_keys',
            'region_keys',
            postgresql_using='gin',
        ),
        Index('ix_guidebook_avalanche_region_snow_day', 'day'),
        {'schema': schema},
    )
