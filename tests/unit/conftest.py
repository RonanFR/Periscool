import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from periscool.db.models.activities import ScholarYear
from periscool.db.models.base import Base


@pytest.fixture
def session():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


@pytest.fixture
def school_years(session):
    session.add_all([ScholarYear(id=2025), ScholarYear(id=2026)])
    session.flush()
