"""Import the past avalanche bulletins of Météo-France from its open archive.

In the API container, for instance the days of the xreports, then everything
(its path: c2corg_api/scripts/jobs/):

    python import_meteofrance_archive.py production.ini --xreports
    python import_meteofrance_archive.py production.ini --from 2016-03-11

Safe to run again (the days imported are skipped) and while the harvest runs
(its days are never written). Exit 1 if a day failed. See
`c2corg_api/jobs/import_meteofrance_archive.py` and docs/harvest.md.
"""

import argparse
import logging
import sys
from datetime import date, datetime, timedelta

from sqlalchemy import engine_from_config
from sqlalchemy.orm import Session

from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.jobs import import_meteofrance_archive
from c2corg_api.models import DBSession

log = logging.getLogger('c2corg_api_import_meteofrance_archive')

# the xreports about snow and ice
ACTIVITIES = ('skitouring', 'snow_ice_mixed', 'ice_climbing', 'alpine_climbing')


def main(argv=sys.argv):
    parser = argparse.ArgumentParser(
        prog='import_meteofrance_archive.py',
        description='Import the past avalanche bulletins of Météo-France, by the '
        'day they are valid for.',
    )
    parser.add_argument('config_uri', help='development.ini, production.ini...')
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument(
        '--from', dest='since', type=date.fromisoformat, help='first day, YYYY-MM-DD'
    )
    which.add_argument(
        '--day', dest='days', type=date.fromisoformat, action='append', help='a day'
    )
    which.add_argument(
        '--xreports', action='store_true', help='the days of the French xreports'
    )
    parser.add_argument(
        '--to',
        dest='until',
        type=date.fromisoformat,
        default=datetime.now(CET).date(),
        help='last day, with --from (default: yesterday)',
    )
    parser.add_argument(
        '--replace', action='store_true', help='import again the days imported'
    )
    parser.add_argument(
        '--pause',
        type=float,
        default=import_meteofrance_archive.PAUSE,
        help='seconds between two requests (default: %(default)s)',
    )
    args, rest = parser.parse_known_args(argv[1:])
    setup_logging(args.config_uri)
    settings = get_appsettings(args.config_uri, options=parse_vars(rest))
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    with Session(DBSession.get_bind()) as session:
        if args.xreports:
            days = import_meteofrance_archive.xreport_days(session, ACTIVITIES)
        elif args.days:
            days = args.days
        else:
            span = (args.until - args.since).days + 1
            days = [args.since + timedelta(days=i) for i in range(span)]
        count = import_meteofrance_archive.run(
            session,
            days,
            replace=args.replace,
            pause=args.pause,
            progress=lambda line: print(line, flush=True),
        )
    print(
        '{bulletins} bulletins of {days} days imported, {skipped} days already '
        'stored, {empty} without bulletin'.format(**count)
    )
    if count['failed']:
        print('Failed: {}'.format(', '.join(map(str, count['failed']))))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
