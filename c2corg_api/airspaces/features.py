"""The airspaces of a box, as GeoJSON (c2corg/c2c_ui#5359).

For the notice of the airspaces a flight crosses, on the pages of paragliding:
asked by a box in WGS84, as the sensitive areas of Biodiv'Sports are, and the
page tells which ones the track or the points of its document really cross. An
airspace that two harvested countries list is answered once, with its limits
as openAIP gives them (see airspaces.tiles).
"""

import json

from sqlalchemy import text

# the widest box answered, in degrees: a cross-country flight of 200 km, not a
# country (the map layer draws those, from the tiles)
MAX_SPAN = 3

# the properties of an airspace, as in the tiles
PROPERTIES = (
    'openaip_id',
    'name',
    'type',
    'icao_class',
    'lower_value',
    'lower_unit',
    'lower_datum',
    'upper_value',
    'upper_unit',
    'upper_datum',
)


def feature_collection(session, bbox):
    """Return the airspaces over `bbox` as a GeoJSON FeatureCollection (WGS84)."""
    minx, miny, maxx, maxy = bbox
    rows = (
        session.execute(
            _FEATURES, {'minx': minx, 'miny': miny, 'maxx': maxx, 'maxy': maxy}
        )
        .mappings()
        .all()
    )
    return {
        'type': 'FeatureCollection',
        'features': [
            {
                'type': 'Feature',
                'id': row['openaip_id'],
                'geometry': json.loads(row['geojson']),
                'properties': {key: row[key] for key in PROPERTIES},
            }
            for row in rows
        ],
    }


_FEATURES = text(
    """
    SELECT DISTINCT ON (a.openaip_id)
           a.openaip_id, a.name, a.type, a.icao_class,
           a.lower_value, a.lower_unit, a.lower_datum,
           a.upper_value, a.upper_unit, a.upper_datum,
           ST_AsGeoJSON(ST_Transform(a.geom, 4326), 5) AS geojson
    FROM guidebook.airspaces a
    WHERE a.geom && ST_Transform(
        ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326), 3857)
    ORDER BY a.openaip_id, a.country
    """
)
