from geoalchemy2 import Geometry
from sqlalchemy import Column, Date, DateTime, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from c2corg_api.models import Base, schema


class AvalancheRegion(Base):
    """A micro-region polygon of an EAWS country file, valid over a period.

    Harvested weekly (avalanche_bulletins.region_polygons) from the EAWS
    `micro-regions` GeoJSON files (gitlab.com/eaws/eaws-regions), served by
    the API (not the UI, c2corg/c2c_ui#5171): answering "which avalanche
    region is this route/outing in" (#2685) with `ST_Intersects(route.geom,
    region.geom)` needs PostGIS, server-side.

    `start_date`/`end_date` are half-open (`start_date <= day < end_date`,
    `end_date` null: still current): a region re-cut between seasons keeps
    its former polygon, a past day needs it. Several ids of the same source
    file are sometimes split across several features of the same validity
    (region_polygons._grouped unions them before storing).
    """

    __tablename__ = 'avalanche_regions'

    region_id = Column(Text, primary_key=True)
    # 166 EAWS features have no start_date: the region is valid since always
    start_date = Column(
        Date, primary_key=True, nullable=False, server_default='1900-01-01'
    )
    end_date = Column(Date)
    # {lang: name}, from micro-regions_names/{lang}.json (region_polygons)
    names = Column(JSONB, nullable=False, server_default='{}')
    # the id prefix ('CH', 'IT-25'), not necessarily who publishes a bulletin
    country = Column(Text, nullable=False)
    # the EAWS source file this polygon comes from ('ES-CT', 'ES-CT-L'):
    # never derived from the id prefix (ES-CT-L-04 is ICGC's, not Lauegi's
    # ES-CT-L, which only publishes L-01..03): see avalanche_bulletins.caaml
    source = Column(Text, nullable=False)
    geom = Column(Geometry(geometry_type='MULTIPOLYGON', srid=3857), nullable=False)
    # simplified for display: ST_CoverageSimplify per source file when
    # available (PostGIS >= 3.4), else ST_SimplifyPreserveTopology
    geom_simplified = Column(
        Geometry(geometry_type='MULTIPOLYGON', srid=3857), nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index('ix_guidebook_avalanche_regions_country', 'country'),
        Index('ix_guidebook_avalanche_regions_source', 'source'),
        {'schema': schema},
    )
