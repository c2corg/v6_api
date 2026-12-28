import logging
import os
import signal
import sys

from sqlalchemy import engine_from_config

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.jobs import configure_scheduler_from_config, stop_scheduler
from c2corg_api.models import DBSession

log = logging.getLogger('c2corg_api_background_jobs')

# a transaction of a job left idle that long is ended by PostgreSQL (its job
# fails, the next run starts again): a job stuck between two statements (its
# process starved of memory, 2026-12-17) must not keep the rows it wrote
# locked, the writes of the API waiting on them. Longer than the pauses of the
# jobs between two statements, a full run of the link suggestions included.
IDLE_IN_TRANSACTION_TIMEOUT_MS = 10 * 60 * 1000


def engine_options():
    """Return the options of the engine of the jobs (engine_from_config)."""
    return {
        'connect_args': {
            'options': '-c idle_in_transaction_session_timeout='
            f'{IDLE_IN_TRANSACTION_TIMEOUT_MS}'
        }
    }


def usage(argv):
    cmd = os.path.basename(argv[0])
    print(f'usage: {cmd} <config_uri> [var=value]\n(example: "{cmd} development.ini")')
    sys.exit(1)


def main(argv=sys.argv):
    if len(argv) < 2:
        usage(argv)
    config_uri = argv[1]
    options = parse_vars(argv[2:])
    setup_logging(config_uri)

    settings = get_appsettings(config_uri, options=options)
    engine = engine_from_config(settings, 'sqlalchemy.', **engine_options())
    DBSession.configure(bind=engine)

    scheduler = configure_scheduler_from_config(settings)

    # `docker stop` (a deployment, a reboot): the job in progress ends first, within
    # the stop_grace_period of the container. Also needed to stop at all: as PID 1
    # of its container, the process ignores a signal it has no handler for.
    def stop(signum, frame):
        stop_scheduler(scheduler)
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    while True:
        signal.pause()


if __name__ == '__main__':
    main()
