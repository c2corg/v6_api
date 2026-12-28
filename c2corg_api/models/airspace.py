from geoalchemy2 import Geometry
from sqlalchemy import Column, DateTime, Index, Integer, SmallInteger, Text, func

from c2corg_api.models import Base, schema


class Airspace(Base):
    """An airspace of openAIP, as harvested for a country (c2corg/c2c_ui#5359).

    Harvested weekly (c2corg_api.airspaces.openaip), never edited: outside the
    wiki tables, as the avalanche regions. Only the types that matter to free
    flight and the airspaces whose floor is below FL195 are kept.

    One row by harvested country and openAIP airspace: an airspace across a
    border is listed by both countries, and each source deletes only its own
    rows, so one country cannot remove what another still lists. Whoever
    reads the table takes one row by `openaip_id`.

    The vertical limits are kept as openAIP gives them (value, unit,
    reference datum), for the information window to show them as published.
    """

    __tablename__ = 'airspaces'

    # the openAIP country the row was harvested for ('FR', 'CH'...)
    country = Column(Text, primary_key=True)
    # the openAIP `_id`
    openaip_id = Column(Text, primary_key=True)
    name = Column(Text, nullable=False)
    # openAIP codes: type (4: CTR, 7: TMA...), ICAO class (0: A ... 8: SUA)
    type = Column(SmallInteger, nullable=False)
    icao_class = Column(SmallInteger)
    # unit (0: m, 1: ft, 6: FL) and reference datum (0: GND, 1: MSL, 2: STD)
    lower_value = Column(Integer)
    lower_unit = Column(SmallInteger)
    lower_datum = Column(SmallInteger)
    upper_value = Column(Integer)
    upper_unit = Column(SmallInteger)
    upper_datum = Column(SmallInteger)
    geom = Column(
        Geometry(geometry_type='MULTIPOLYGON', srid=3857, spatial_index=False),
        nullable=False,
    )
    # openAIP's `updatedAt` of the airspace
    source_updated_at = Column(DateTime(timezone=True))
    # when the row was last written (an airspace that did not change is not)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index('airspaces_geom_idx', 'geom', postgresql_using='gist'),
        {'schema': schema},
    )
