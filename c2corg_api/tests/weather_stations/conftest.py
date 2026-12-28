import pytest
from sqlalchemy.orm import Session

from c2corg_api.tests.harvest.conftest import clock, harvest_session

__all__ = ['clock', 'harvest_session']


@pytest.fixture
def db_session(db_connection):
    """Return a session in the test's transaction (rolled back at its end)."""
    db_connection.begin_nested()
    session = Session(bind=db_connection)
    yield session
    session.close()
