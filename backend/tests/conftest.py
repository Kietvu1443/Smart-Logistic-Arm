from pathlib import Path
import sys

import pytest
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import database_url


@pytest.fixture(scope="session")
def runtime():
    engine = create_engine(database_url(test=True))
    with engine.connect() as connection:
        identity = connection.execute(text("SELECT current_database(), current_user")).one()
        if identity != ("kilo_arm_test", "kilo_runtime"):
            pytest.fail("M1 tests require the dedicated PostgreSQL test database and runtime role")
    yield engine
    engine.dispose()


@pytest.fixture
def db(runtime):
    with runtime.connect() as connection, connection.begin() as transaction:
        yield connection
        transaction.rollback()
