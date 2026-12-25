"""Rebuild the stored Norwegian avalanche bulletins (temporary).

Whoever deploys the fix of the unrated days of NVE runs it once on each
environment, after both the API and the scheduler run the new image (the
previous one could store them again), in the API container:
`python c2corg_api/scripts/jobs/backfill_norway_bulletins.py production.ini`.
`make backfill-norway-bulletins` is for development only (development.ini).
Safe to run again, and while the harvest runs, but not around 02:00 (scheduler
time), when the daily prune could delete a forecast being restored; running it
again afterwards is safe. Exit 1 if a region failed. See
`c2corg_api/jobs/backfill_norway_bulletins.py`.
"""

import argparse
import logging
import sys
from datetime import date

from sqlalchemy import engine_from_config
from sqlalchemy.orm import Session

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.jobs import backfill_norway_bulletins
from c2corg_api.models import DBSession

log = logging.getLogger('c2corg_api_backfill_norway_bulletins')


def main(argv=sys.argv):
    parser = argparse.ArgumentParser(
        prog='backfill_norway_bulletins.py',
        description='Remove the unrated days of NVE stored as bulletins of '
        'Norway, and ask NVE the forecasts they hid.',
    )
    parser.add_argument('config_uri', help='development.ini, production.ini...')
    parser.add_argument(
        '--from',
        dest='since',
        type=date.fromisoformat,
        default=backfill_norway_bulletins.SINCE,
        help='first day asked to NVE, YYYY-MM-DD (default: %(default)s)',
    )
    args, rest = parser.parse_known_args(argv[1:])
    setup_logging(args.config_uri)
    settings = get_appsettings(args.config_uri, options=parse_vars(rest))
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    with Session(DBSession.get_bind()) as session:
        count = backfill_norway_bulletins.backfill(
            session, since=args.since, progress=lambda line: print(line, flush=True)
        )
    print(
        '{removed} unrated days removed, {bulletins} bulletins of {regions} '
        'regions read'.format(**count)
    )
    if count['failed']:
        print('Failed, run again: {}'.format(', '.join(count['failed'])))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
