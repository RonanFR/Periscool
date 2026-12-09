import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from periscool.db.models.activities import Activity
from periscool.db.models.student_answers import ActivityPreference
from periscool.db.models.student_forms import StudentFormSettings
from periscool.db.models.students import Student
from periscool.db.session import create_session_factory
from periscool.services.admin_school import lock_school, save_student
from periscool.services.student_forms import StudentFormStaleSubmission


@pytest.fixture
def database(monkeypatch):
    url = os.environ.get("PERISCOOL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set PERISCOOL_TEST_DATABASE_URL for isolated PostgreSQL tests.")
    engine = create_engine(url)
    schema = "cockpit_test_" + uuid4().hex
    with engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
    monkeypatch.setenv("DATABASE_URL", scoped_url.render_as_string(hide_password=False))
    scoped_engine = create_engine(scoped_url)
    try:
        yield scoped_engine, Config("alembic.ini")
    finally:
        scoped_engine.dispose()
        with engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def test_migration_preserves_global_catalogue_and_yearly_answers(database):
    engine, config = database
    command.upgrade(config, "24fadad45c9f")
    student_id, activity_id = uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO scholar_years (id) VALUES (2025), (2026)"))
        connection.execute(text("INSERT INTO students (id, first_name, last_name) VALUES (:id, 'Élodie', 'Example')"), {"id": student_id})
        connection.execute(text("INSERT INTO activities (id, name, duration) VALUES (:id, 'Art', 60)"), {"id": activity_id})
        connection.execute(text("INSERT INTO activity_preferences (student_id, year_id, activity_id, rank) VALUES (:student, 2025, :activity, 1), (:student, 2026, :activity, 1)"), {"student": student_id, "activity": activity_id})
        connection.execute(text("INSERT INTO school_settings (id, active_year_id) VALUES (1, 2026)"))
        connection.execute(text("INSERT INTO student_form_settings (id, form_editing_enabled) VALUES (1, true)"))
    command.upgrade(config, "head")
    command.check(config)
    with create_session_factory(engine)() as session:
        student = session.get(Student, student_id)
        assert student.first_name == "Élodie" and student.first_name_key == "élodie"
        activities = {activity.year_id: activity for activity in session.scalars(select(Activity))}
        assert set(activities) == {2025, 2026}
        assert activities[2025].id == activity_id
        assert activities[2026].id != activity_id
        preferences = list(session.scalars(select(ActivityPreference)))
        assert len(preferences) == 2
        assert all(row.activity_id == activities[row.year_id].id and row.rank == 1 for row in preferences)
        assert session.get(StudentFormSettings, 2026).form_editing_enabled
        assert session.get(StudentFormSettings, 2025) is None


def test_migration_rejects_duplicate_names_without_merging(database):
    engine, config = database
    command.upgrade(config, "24fadad45c9f")
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO students (id, first_name, last_name) VALUES (:one, 'Alex', 'Example'), (:two, ' alex ', 'EXAMPLE')"), {"one": uuid4(), "two": uuid4()})
    with pytest.raises(RuntimeError, match="Duplicate student names"):
        command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM students")) == 2
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "24fadad45c9f"


def test_school_lock_serializes_imports_and_rejects_stale_student_edits(database):
    engine, config = database
    command.upgrade(config, "head")
    sessions = create_session_factory(engine)
    with sessions.begin() as session:
        student = save_student(session, student_id=None, first_name="Alex", last_name="Example", class_name="")
        student_id = student.id
    started, acquired = Event(), Event()

    def competing_edit():
        with sessions.begin() as session:
            started.set()
            lock_school(session)
            acquired.set()
            save_student(session, student_id=student_id, first_name="Alex", last_name="Example", class_name="CE1", expected_version=0)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with sessions.begin() as session:
            lock_school(session)
            future = executor.submit(competing_edit)
            assert started.wait(5)
            assert not acquired.wait(0.2)
            save_student(session, student_id=student_id, first_name="Alex", last_name="Example", class_name="CP", expected_version=0)
        with pytest.raises(StudentFormStaleSubmission):
            future.result(timeout=5)
    with sessions() as session:
        assert session.get(Student, student_id).version == 1
