import pytest
from sqlalchemy.orm import Session


@pytest.fixture
def db_session(db_connection):
    """Return a session in the test's transaction (rolled back at its end)."""
    db_connection.begin_nested()
    session = Session(bind=db_connection)
    yield session
    session.close()
