"""The tiles generator (transport_tiles/) reads the database with its own SQL.

It lives next to the API so that a change of the tables breaks these tests, and
not the generation of the map.
"""

import os
import sys

from sqlalchemy import func, text

from c2corg_api.models.stoparea import NavitiaMapLine, NavitiaMapStop, Stoparea

# its modules import each other by their name, as in their image
sys.path.append(os.path.join(os.path.dirname(__file__), '../../../transport_tiles'))

import match


def rows_of(session, query, row_type):
    rows = [row_type(*row) for row in session.execute(text(query))]
    return [row for row in rows if 'TEST:93' in row.navitia_id]


class TestMatchQueries:
    def test_the_stops_and_lines_of_the_map(self, session):
        session.add(
            NavitiaMapStop(
                navitia_id='stop_area:TEST:9301',
                name='Gare du lac',
                region='fr-se',
                lon=6.1234,
                lat=45.9012,
                line_ids=['line:TEST:9301'],
            )
        )
        session.add(
            NavitiaMapLine(
                navitia_id='line:TEST:9301',
                code='A',
                name='Line A',
                network='Sibra',
                mode='Bus',
                region='fr-se',
            )
        )
        session.flush()

        assert rows_of(session, match.STOPS_QUERY, match.Stop) == [
            (
                'stop_area:TEST:9301',
                'Gare du lac',
                'fr-se',
                6.1234,
                45.9012,
                ['line:TEST:9301'],
            )
        ]
        assert rows_of(session, match.LINES_QUERY, match.Line) == [
            ('line:TEST:9301', 'A', 'Line A', 'Sibra', 'fr-se')
        ]

    def test_a_stop_area_of_several_lines_is_one_access_stop(self, session):
        for stoparea_id, line, positioned in (
            (9302, 'Bus A - Line A', True),
            (9303, 'Bus B - Line B', True),
            # without position, it cannot be drawn
            (9304, 'Bus C - Line C', False),
        ):
            # the column is in web mercator (3857), like the other positions
            point = func.ST_Transform(
                func.ST_SetSRID(func.ST_MakePoint(6.1234, 45.9012), 4326), 3857
            )
            session.add(
                Stoparea(
                    stoparea_id=stoparea_id,
                    navitia_id=f'stop_area:TEST:{9302 if positioned else 9304}',
                    stoparea_name='Gare du lac',
                    line=line,
                    operator='Sibra',
                    geom=point if positioned else None,
                )
            )
        session.flush()

        (stop,) = rows_of(session, match.ACCESS_QUERY, match.AccessStop)

        assert stop.navitia_id == 'stop_area:TEST:9302'
        assert (stop.name, stop.operator) == ('Gare du lac', 'Sibra')
        assert stop.labels == ['Bus A - Line A', 'Bus B - Line B']
        assert (round(stop.lon, 4), round(stop.lat, 4)) == (6.1234, 45.9012)
