"""Fill the snow figures and the trend of the avalanche bulletins already stored.

`make backfill-avalanche-days`. Run once after `alembic upgrade head` has added
the table and the column (the migration does not fill them). Safe to run again,
and while the harvest runs. See `c2corg_api/jobs/backfill_avalanche_days.py`.
"""

import argparse
import logging
import sys

from sqlalchemy import engine_from_config
from sqlalchemy.orm import Session

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.jobs import backfill_avalanche_days
from c2corg_api.models import DBSession

log = logging.getLogger('c2corg_api_backfill_avalanche_days')


def main(argv=sys.argv):
    parser = argparse.ArgumentParser(
        prog='backfill_avalanche_days.py',
        description='Write the snow of each region and day, and the trend of the '
        'danger, from the bulletins and the weather already stored.',
    )
    parser.add_argument('config_uri', help='development.ini, production.ini...')
    parser.add_argument(
        '--batch',
        type=int,
        default=backfill_avalanche_days.BATCH,
        help='rows read per transaction (default: %(default)s)',
    )
    args, rest = parser.parse_known_args(argv[1:])
    if args.batch < 1:
        parser.error('--batch must be greater than zero')
    setup_logging(args.config_uri)
    settings = get_appsettings(args.config_uri, options=parse_vars(rest))
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    with Session(DBSession.get_bind()) as session:
        count = backfill_avalanche_days.backfill(
            session, batch=args.batch, progress=lambda line: print(line, flush=True)
        )
    print(
        '{bulletins} bulletins of Météo-France and {periods} weather periods read, '
        '{trends} trends written'.format(**count)
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
