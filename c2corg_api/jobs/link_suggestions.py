import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from c2corg_api.linksuggest import runs
from c2corg_api.models import DBSession

log = logging.getLogger(__name__)

# a key of pg_try_advisory_lock: one run at a time, whatever the processes
_LOCK_KEY = 0x6C6E6B73  # "lnks"

# the index, kept in memory by the scheduler's process between the runs
_STATE = runs.State()


def link_suggestions_enabled(settings):
    """Tell whether the scheduler suggests links (`link_suggestions.enabled`)."""
    value = str(settings.get('link_suggestions.enabled', 'false')).strip().lower()
    return value in ('true', '1', 'yes', 'on')


def suggest_links(settings=None):
    """Update the suggestions of internal links: the full run when due, else edits."""
    bind = DBSession.get_bind()
    # the lock belongs to a connection of its own, in autocommit (see linkcheck)
    with bind.connect().execution_options(isolation_level='AUTOCOMMIT') as lock:
        if not lock.execute(
            text('select pg_try_advisory_lock(:key)'), {'key': _LOCK_KEY}
        ).scalar():
            log.info('Link suggestions: another run is going on')
            return None
        try:
            with Session(bind, expire_on_commit=False) as session:
                return runs.run(session, _STATE)
        finally:
            lock.execute(text('select pg_advisory_unlock(:key)'), {'key': _LOCK_KEY})
