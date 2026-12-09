from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from periscool.db.models.activities import ScholarYear
from periscool.db.models.base import Base
from periscool.db.session import create_db_engine, create_session_factory

ROOT = Path(__file__).resolve().parents[2]


def test_database_url_is_required(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_db_engine()


def test_migration_and_transaction_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'database.sqlite'}")
    config = Config(str(ROOT / "alembic.ini"))
    command.upgrade(config, "head")
    command.check(config)

    engine = create_db_engine()
    try:
        tables = set(inspect(engine).get_table_names())
        assert "student_form_submissions" not in tables
        assert tables == set(Base.metadata.tables) | {"alembic_version"}
        sessions = create_session_factory(engine)
        with sessions.begin() as session:
            session.add(ScholarYear(id=2025))
        with pytest.raises(ValueError, match="abort"), sessions.begin() as session:
            session.add(ScholarYear(id=2026))
            session.flush()
            raise ValueError("abort")
        with sessions() as session:
            assert session.get(ScholarYear, 2025) is not None
            assert session.get(ScholarYear, 2026) is None

        command.downgrade(config, "base")
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        engine.dispose()


def test_migration_compiles_for_postgresql(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://user:password@localhost/periscool"
    )
    output = StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    command.upgrade(config, "24fadad45c9f", sql=True)
    sql = output.getvalue()
    assert "CREATE TABLE activities" in sql
    assert "id UUID NOT NULL" in sql
    assert "REFERENCES scholar_periods (year_id, id)" in sql
    assert "ON student_form_links (student_id, year_id) WHERE revoked_at IS NULL" in sql
