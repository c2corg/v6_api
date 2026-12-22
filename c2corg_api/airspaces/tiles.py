"""The airspaces as Mapbox vector tiles, for the map layer (c2corg/c2c_ui#5359).

One layer, `airspaces`, of the airspaces harvested from openAIP
(airspaces.openaip): a polygon by airspace, with its openAIP id, name, type,
ICAO class and vertical limits as openAIP gives them. An airspace that two
harvested countries list is drawn once.
"""

from sqlalchemy import text

# the name of the layer in a tile
LAYER = 'airspaces'
# the size of a tile in its own coordinates, and the margin around it a
# polygon is clipped to (so that its outline does not show at the edges)
EXTENT = 4096
BUFFER = 64

# under this zoom, a tile would hold the airspaces of whole countries: an
# empty tile instead (the layer is not drawn that far out)
MIN_ZOOM = 5
# at 12, the 4096 extent is already about 2 m: the map overzooms from there
MAX_ZOOM = 12


def tile(session, z, x, y):
    """Return the vector tile z/x/y of the airspaces (bytes, maybe empty)."""
    if z < MIN_ZOOM:
        return b''
    content = session.execute(
        _TILE,
        {
            'z': z,
            'x': x,
            'y': y,
            'margin': BUFFER / EXTENT,
            'extent': EXTENT,
            'buffer': BUFFER,
            'layer': LAYER,
        },
    ).scalar()
    return bytes(content or b'')


def version(session):
    """Return what changes when the airspaces do: their count, last write."""
    count, last = session.execute(_VERSION).one()
    return f'{count}:{last.isoformat() if last else ""}'


_TILE = text(
    """
    WITH tile AS (
        SELECT ST_TileEnvelope(:z, :x, :y) AS envelope,
               ST_TileEnvelope(:z, :x, :y, margin => :margin) AS area
    ),
    features AS (
        SELECT DISTINCT ON (a.openaip_id)
               a.openaip_id, a.name, a.type, a.icao_class,
               a.lower_value, a.lower_unit, a.lower_datum,
               a.upper_value, a.upper_unit, a.upper_datum,
               ST_AsMVTGeom(a.geom, CAST(tile.envelope AS box2d),
                            :extent, :buffer, true) AS geom
        FROM guidebook.airspaces a, tile
        WHERE a.geom && tile.area
        ORDER BY a.openaip_id, a.country
    )
    SELECT COALESCE(ST_AsMVT(features, CAST(:layer AS text), :extent, 'geom'),
                    CAST('' AS bytea))
    FROM features
    WHERE geom IS NOT NULL
    """
)

_VERSION = text('SELECT count(*), max(updated_at) FROM guidebook.airspaces')
