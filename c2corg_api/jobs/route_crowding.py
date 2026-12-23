import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from c2corg_api.models import DBSession

log = logging.getLogger(__name__)


def refresh_route_crowding():
    """Compute again the crowding of the routes by month (route_month_crowding)."""
    # CONCURRENTLY: the API reads the former rows meanwhile (its unique index)
    # A plain session on the engine configured on DBSession, as purge_token.
    with Session(DBSession.get_bind()) as session:
        session.execute(
            text(
                'REFRESH MATERIALIZED VIEW CONCURRENTLY guidebook.route_month_crowding'
            )
        )
        session.commit()
    log.info('Refreshed the crowding of the routes')
