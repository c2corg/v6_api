"""Compute the estimated duration of the routes saved (routes.calculated_duration).

The API computes the duration of a route each time it is saved
(`c2corg_api.calculate_route_duration`); this command computes it for the
routes saved before, or all of them again after a change of the formula. The
same computation: `c2corg_api.compute_route_duration`.

In one transaction, only the routes whose duration changes are written,
unless they were saved during the run (the API computed theirs). The
cached route pages show the new duration once their cache is renewed.

    compute_route_durations production.ini --dry-run
    compute_route_durations production.ini
"""

import argparse
import sys

from sqlalchemy import engine_from_config, select, text

from c2corg_api import compute_route_duration
from c2corg_api.config import get_appsettings, setup_logging
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.document import Document
from c2corg_api.models.route import Route


def read_routes(connection, area_id=None):
    """Return the routes, with what their duration needs and their duration."""
    routes = Route.__table__
    documents = Document.__table__
    query = (
        select(
            routes.c.document_id,
            # a route saved after this read keeps the duration the API computed
            documents.c.version,
            routes.c.activities,
            routes.c.route_length,
            routes.c.height_diff_up,
            routes.c.height_diff_down,
            routes.c.height_diff_difficulties,
            routes.c.calculated_duration,
        )
        .join_from(routes, documents, documents.c.document_id == routes.c.document_id)
        .order_by(routes.c.document_id)
    )
    if area_id is not None:
        areas = AreaAssociation.__table__
        query = query.where(
            select(areas.c.document_id)
            .where(areas.c.document_id == routes.c.document_id)
            .where(areas.c.area_id == area_id)
            .exists()
        )
    return connection.execute(query).all()


def changed_durations(routes):
    """Return {route id: (duration in days or None, version read)}.

    Only the routes whose duration changes.
    """
    changes = {}
    for route in routes:
        duration = compute_route_duration(route)
        if duration != route.calculated_duration:
            changes[route.document_id] = (duration, route.version)
    return changes


def save(connection, changes):
    """Write the durations of the routes not saved since they were read.

    A route saved meanwhile has a new version: the API computed its duration
    from its new data, kept.
    """
    if changes:
        connection.execute(
            text(
                """
                UPDATE guidebook.routes r SET calculated_duration = :duration
                FROM guidebook.documents d
                WHERE r.document_id = :route_id
                  AND d.document_id = r.document_id
                  AND d.version = :version
                """
            ),
            [
                {'route_id': route_id, 'duration': duration, 'version': version}
                for route_id, (duration, version) in changes.items()
            ],
        )


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description='Compute the estimated duration of the routes saved.'
    )
    parser.add_argument('config_uri', help='the settings, e.g. production.ini')
    parser.add_argument(
        '--area', type=int, help='only the routes of this area (default: all)'
    )
    parser.add_argument(
        '--dry-run', action='store_true', help='compute them, save nothing'
    )
    return parser.parse_args(argv[1:])


def main(argv=sys.argv):
    args = parse_args(argv)
    setup_logging(args.config_uri)
    engine = engine_from_config(get_appsettings(args.config_uri), 'sqlalchemy.')
    with engine.connect() as connection:
        routes = read_routes(connection, args.area)
    changes = changed_durations(routes)
    without = sum(1 for duration, _ in changes.values() if duration is None)
    print(
        f'{len(routes)} routes, {len(changes)} durations change '
        f'({without} of them to none: incoherent data, or under 30 min '
        'or over 18 h)'
    )
    if args.dry_run:
        print('Dry run: nothing saved')
        return 0
    with engine.begin() as connection:
        save(connection, changes)
    print('Saved')
    return 0


if __name__ == '__main__':
    sys.exit(main())
