"""Compute the public transport rating of the routes saved.

The API computes the rating of a route from its accesses, each time the route
or one of them is saved, linked or unlinked (`views.route.update_pt_rating`).
This command computes it for the routes saved before, with the same
computation (`views.route.compute_pt_rating`): most have none, some have an old
one. A route without access gets "unknown service", as when it is saved.

Only the routes whose rating changes are written, without a new version. Each
batch is a transaction: a run that stops keeps what it wrote, and a new one
goes on with the rest. The cached route pages show the new rating once their
cache is renewed.

    compute_route_ratings production.ini --dry-run
    compute_route_ratings production.ini
"""

import argparse
import logging
import sys
from collections import Counter, defaultdict

from sqlalchemy import and_, engine_from_config, or_, select, update

from c2corg_api.config import get_appsettings, setup_logging
from c2corg_api.models import DBSession
from c2corg_api.models.association import Association
from c2corg_api.models.document import Document
from c2corg_api.models.route import Route
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.views.route import compute_pt_rating

BATCH_SIZE = 500

_routes = Route.__table__


def _lock(session, route_ids):
    """Lock the routes, and return those locked.

    The accesses are read after this: a rating the API computes meanwhile is
    written after ours. The routes being written now are skipped, not waited
    for: the API computes theirs, and the save of an access locks its routes in
    any order (a deadlock).
    """
    return (
        session.execute(
            select(_routes.c.document_id)
            .where(_routes.c.document_id.in_(route_ids))
            .with_for_update(key_share=True, skip_locked=True)
        )
        .scalars()
        .all()
    )


def _accesses(session, route_ids):
    """Return {route id: its accesses}, whichever is the parent."""
    accesses = defaultdict(list)
    rows = session.execute(
        select(Association, Waypoint)
        .join(
            Waypoint,
            or_(
                and_(
                    Association.child_document_id.in_(route_ids),
                    Waypoint.document_id == Association.parent_document_id,
                ),
                and_(
                    Association.parent_document_id.in_(route_ids),
                    Waypoint.document_id == Association.child_document_id,
                ),
            ),
        )
        .where(Waypoint.waypoint_type == 'access')
        .order_by(Waypoint.document_id)
    )
    for association, access in rows:
        route_id = (
            association.child_document_id
            if access.document_id == association.parent_document_id
            else association.parent_document_id
        )
        accesses[route_id].append(access)
    return accesses


def compute_ratings(session, dry_run=False, batch_size=BATCH_SIZE):
    """Write the ratings that change.

    Return the routes read, the routes skipped (being saved), and the changes:
    {(before, after): routes}.
    """
    read, skipped, changes = 0, 0, Counter()
    last_id = 0
    while True:
        route_ids = (
            session.execute(
                select(Document.document_id)
                .join(_routes, _routes.c.document_id == Document.document_id)
                .where(Document.document_id > last_id, Document.redirects_to.is_(None))
                .order_by(Document.document_id)
                .limit(batch_size)
            )
            .scalars()
            .all()
        )
        if not route_ids:
            return read, skipped, changes
        last_id = route_ids[-1]
        read += len(route_ids)
        if not dry_run:
            locked = _lock(session, route_ids)
            skipped += len(route_ids) - len(locked)
            route_ids = locked

        accesses = _accesses(session, route_ids)
        by_rating = defaultdict(list)
        for route in session.scalars(
            select(Route).where(Route.document_id.in_(route_ids))
        ):
            before = route.public_transportation_rating
            after = compute_pt_rating(route, accesses[route.document_id])
            if after != before:
                changes[before, after] += 1
                by_rating[after].append(route.document_id)
        if not dry_run:
            for rating, ids in by_rating.items():
                session.execute(
                    update(_routes)
                    .where(_routes.c.document_id.in_(ids))
                    .values(public_transportation_rating=rating)
                )
            session.commit()
        session.expunge_all()


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description='Compute the public transport rating of the routes saved.'
    )
    parser.add_argument('config_uri', help='the settings, e.g. production.ini')
    parser.add_argument(
        '--dry-run', action='store_true', help='compute them, save nothing'
    )
    return parser.parse_args(argv[1:])


def main(argv=sys.argv):
    args = parse_args(argv)
    setup_logging(args.config_uri)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARN)
    settings = get_appsettings(args.config_uri)
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    try:
        read, skipped, changes = compute_ratings(DBSession, dry_run=args.dry_run)
    finally:
        DBSession.remove()
    print(f'{read} routes, {changes.total()} ratings change:')
    for (before, after), count in changes.most_common():
        print(f'  {before or "none"} -> {after or "none"}: {count}')
    if skipped:
        print(f'{skipped} routes skipped, being saved: run the command again')
    print('Dry run: nothing saved' if args.dry_run else 'Saved')
    return 0


if __name__ == '__main__':
    sys.exit(main())
