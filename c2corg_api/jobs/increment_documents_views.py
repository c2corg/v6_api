import logging

from sqlalchemy.orm import Session

from c2corg_api.models import DBSession
from c2corg_api.view_count import ViewCounter

log = logging.getLogger(__name__)


def increment_documents_views(settings):
    """Add the views counted in Redis to the `view_count` of the documents."""
    # the Redis client of a run, closed after it: one run every few minutes
    view_counter = ViewCounter.from_settings(settings)
    try:
        # A plain session on the engine configured on DBSession by
        # c2corg_api/scripts/jobs/scheduler.py, as purge_token does.
        with Session(DBSession.get_bind()) as session:
            return view_counter.flush(session)
    finally:
        view_counter.redis.close()
