"""The vector tiles of the airspaces (c2corg/c2c_ui#5359)."""

from c2corg_api.airspaces import tiles
from c2corg_api.airspaces.openaip import OpenAipAirspacesHarvester
from c2corg_api.tests.airspaces.test_openaip import airspace, payload

# the tile of zoom 10 over Annecy, where the test airspace is
ANNECY = (10, 529, 364)
# a tile of the same zoom far from it
FAR = (10, 0, 0)


def store(session, country, *items):
    OpenAipAirspacesHarvester().store(session, country, payload(*items))
    session.flush()


def test_tile_over_an_airspace(session):
    store(session, 'FR', airspace())
    content = tiles.tile(session, *ANNECY)
    assert isinstance(content, bytes)
    # the layer, and a property of the airspace, are in the tile
    assert tiles.LAYER.encode() in content
    assert b'ANNECY CTR' in content


def test_tile_far_from_the_airspaces(session):
    store(session, 'FR', airspace())
    assert b'ANNECY CTR' not in tiles.tile(session, *FAR)


def test_empty_under_the_minimum_zoom(session):
    store(session, 'FR', airspace())
    assert tiles.tile(session, tiles.MIN_ZOOM - 1, 0, 0) == b''


def test_an_airspace_of_two_countries_is_drawn_once(session):
    store(session, 'FR', airspace())
    once = tiles.tile(session, *ANNECY)
    # the same airspace, listed by Switzerland too
    store(session, 'CH', airspace())
    assert tiles.tile(session, *ANNECY) == once


def test_version_follows_the_rows(session):
    before = tiles.version(session)
    store(session, 'FR', airspace())
    written = tiles.version(session)
    assert written != before
    # the same airspaces again: nothing written
    store(session, 'FR', airspace())
    assert tiles.version(session) == written
    store(session, 'FR', airspace(name='ANNECY CTR 2'))
    assert tiles.version(session) != written
