"""Fill `partner_routes` from the partner outings stored before the table.

`make fill-partner-routes`. Run once after `alembic upgrade head` has added the
table (the migration does not fill it: the API is deployed alone). Safe to run
again, and while the harvest runs. See `c2corg_api/jobs/partner_routes.py`.
"""

import argparse
import datetime
import logging
import sys

from sqlalchemy import engine_from_config
from sqlalchemy.orm import Session

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.jobs import partner_routes
from c2corg_api.models import DBSession

log = logging.getLogger('c2corg_api_fill_partner_routes')


def main(argv=sys.argv):
    parser = argparse.ArgumentParser(
        prog='fill_partner_routes.py',
        description='Write the partner routes the stored outings name, with their '
        'waypoints; the facts of the sites arrive with the next harvest runs.',
    )
    parser.add_argument('config_uri', help='development.ini, production.ini...')
    parser.add_argument(
        '--batch',
        type=int,
        default=partner_routes.FILL_BATCH,
        help='outings per transaction (default: %(default)s)',
    )
    args, rest = parser.parse_known_args(argv[1:])
    if args.batch < 1:
        parser.error('--batch must be greater than zero')
    setup_logging(args.config_uri)
    settings = get_appsettings(args.config_uri, options=parse_vars(rest))
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    with Session(DBSession.get_bind()) as session:
        count = partner_routes.fill_routes(
            session,
            datetime.datetime.now(datetime.UTC),
            batch=args.batch,
            progress=lambda line: print(line, flush=True),
        )
    print(f'{count} partner routes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
