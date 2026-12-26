import os

import pytest

from farmcheck import db

URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def database():
    if not URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    with db.connect(URL) as conn:
        db.migrate(conn)
    return URL


@pytest.fixture
def conn(database):
    """A connection whose changes are thrown away after the test."""
    with db.connect(database) as connection:
        connection.execute("SELECT 1")  # opens the transaction that rollback undoes
        yield connection
        connection.rollback()
