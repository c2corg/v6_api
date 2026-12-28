"""The lines and stops of Navitia that the public transport map can show.

Imported by update_navitia_stopareas. Navitia is paid per request, so nothing is
asked for an id that is not in these tables: anybody can send any id to the API.
"""

from typing import NamedTuple

from sqlalchemy import func

from c2corg_api.models.stoparea import NavitiaMapLine, NavitiaMapStop, Stoparea


class KnownStop(NamedTuple):
    navitia_id: str
    name: str
    # the Navitia coverage, None for a stop outside those of the map
    region: str | None
    lon: float
    lat: float


class KnownLine(NamedTuple):
    navitia_id: str
    code: str
    name: str
    network: str
    mode: str
    region: str


def find_stop(session, navitia_id):
    """Return a stop of the map, or None."""
    stop = session.get(NavitiaMapStop, navitia_id)
    if stop:
        return KnownStop(stop.navitia_id, stop.name, stop.region, stop.lon, stop.lat)
    # the map also has the stops of the access waypoints outside its regions
    point = func.ST_Transform(Stoparea.geom, 4326)
    row = (
        session.query(Stoparea.stoparea_name, func.ST_X(point), func.ST_Y(point))
        .filter(Stoparea.navitia_id == navitia_id, Stoparea.geom.isnot(None))
        .order_by(Stoparea.stoparea_id)
        .first()
    )
    return row and KnownStop(navitia_id, row[0], None, row[1], row[2])


def find_line(session, navitia_id):
    """Return a line of the map, or None."""
    line = session.get(NavitiaMapLine, navitia_id)
    return line and KnownLine(
        line.navitia_id, line.code, line.name, line.network, line.mode, line.region
    )
