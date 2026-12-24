"""Fill the days of the ARPA Piemonte stations from its validated archive.

Run once, after the harvest has read the station list (the stations must be
stored); safe to run again. The API is slow: the whole history of a station
took about 100 s on 2026-12-24, two hours for all of them (`--since` shortens
it). See `c2corg_api/weather_stations/arpa_piemonte_archive.py`.
"""

import argparse
import sys
from datetime import date

from sqlalchemy import engine_from_config
from sqlalchemy.orm import Session

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.models import DBSession
from c2corg_api.weather_stations import arpa_piemonte_archive


def main(argv=sys.argv):
    parser = argparse.ArgumentParser(
        prog='backfill_weather_arpa_days.py',
        description='Write the daily snow of the Piemonte stations from the '
        'archive of ARPA Piemonte.',
    )
    parser.add_argument('config_uri', help='development.ini, production.ini...')
    parser.add_argument('--since', type=date.fromisoformat, help='first day')
    parser.add_argument(
        '--station', action='append', help='only this code (PIE_004), repeatable'
    )
    args, rest = parser.parse_known_args(argv[1:])
    setup_logging(args.config_uri)
    settings = get_appsettings(args.config_uri, options=parse_vars(rest))
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
    with Session(DBSession.get_bind()) as session:
        count = arpa_piemonte_archive.backfill(
            session,
            since=args.since,
            codes=args.station,
            progress=lambda line: print(line, flush=True),
        )
    print(
        '{stations} stations, {days} days written, {unmatched} stations not in '
        'the archive, {failed} failed (run again)'.format(**count)
    )
    return 1 if count['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
