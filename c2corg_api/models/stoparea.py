from geoalchemy2 import shape
from geoalchemy2.types import Geometry
from sqlalchemy import Column, Float, Integer, String
from sqlalchemy.dialects.postgresql import ARRAY

from c2corg_api.models import Base, schema
from c2corg_api.models.utils import copy_attributes


class _StopareaMixin:
    navitia_id = Column(String, nullable=False)
    stoparea_name = Column(String, nullable=False)
    line = Column(String, nullable=False)
    operator = Column(String, nullable=False)
    # the SRID of the column created by the migration bb61456d557f
    geom = Column(Geometry('POINT', srid=3857))


attributes = ['navitia_id', 'stoparea_name', 'line', 'operator', 'geom']


class Stoparea(Base, _StopareaMixin):
    """Stoparea model representing a stop area."""

    __tablename__ = 'stopareas'
    __table_args__ = {'schema': schema, 'extend_existing': True}

    stoparea_id = Column(Integer, primary_key=True)

    def update(self, other):
        copy_attributes(other, self, attributes)

    def to_dict(self):
        return {
            'id': self.stoparea_id,
            'navitia_id': self.navitia_id,
            'stoparea_name': self.stoparea_name,
            'line': self.line,
            'operator': self.operator,
            'coordinates': {
                'x': shape.to_shape(self.geom).x,
                'y': shape.to_shape(self.geom).y,
            }
            if self.geom is not None
            else None,
        }


class NavitiaMapStop(Base):
    """A stop area of the regions of the public transport map.

    All of them, unlike `stopareas` (those near an access waypoint): the
    generator of the map (transport_tiles/) looks there for the Navitia ids of
    the stops and lines of OpenStreetMap. Written by update_navitia_stopareas.
    """

    __tablename__ = 'navitia_map_stops'
    __table_args__ = {'schema': schema}

    navitia_id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    # the Navitia coverage to ask the timetables to (fr-se, ch...)
    region = Column(String, nullable=False)
    lon = Column(Float, nullable=False)
    lat = Column(Float, nullable=False)
    line_ids = Column(ARRAY(String), nullable=False)


class NavitiaMapLine(Base):
    """A line of the stop areas of `navitia_map_stops`."""

    __tablename__ = 'navitia_map_lines'
    __table_args__ = {'schema': schema}

    navitia_id = Column(String, primary_key=True)
    code = Column(String, nullable=False)
    name = Column(String, nullable=False)
    network = Column(String, nullable=False)
    mode = Column(String, nullable=False)
    region = Column(String, nullable=False)
