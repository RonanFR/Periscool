import hashlib
import re
from urllib.parse import urlencode
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from periscool.db.models.activities import Activity, ScholarPeriod, ScholarYear
from periscool.db.models.base import Base
from periscool.db.models.parent_forms import (
    ParentFormCsrfToken,
    ParentFormLink,
    ParentFormRevision,
    ParentFormSubmission,
)
from periscool.db.models.students import CanteenAttendance, Student
from periscool.db.models.wishes import ActivityPreference, WeekdayAvailability
from periscool.services.parent_forms import (
    create_parent_form_link,
    revoke_parent_form_link,
    set_active_parent_form_year,
    set_parent_editing_enabled,
)
from periscool.web.parent_forms import create_app


def create_form_app():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    student_id = uuid4()
    activity_ids = [uuid4(), uuid4()]
    with sessions.begin() as session:
        session.add_all([ScholarYear(id=2025), ScholarYear(id=2026)])
        session.flush()
        session.add(Student(id=student_id, first_name="Alex", last_name="Example"))
        session.flush()
        session.add_all(
            [
                ScholarPeriod(year_id=2025, id=1),
                ScholarPeriod(year_id=2026, id=1),
                Activity(id=activity_ids[0], name="Art", duration=60),
                Activity(id=activity_ids[1], name="Chess", duration=60),
                CanteenAttendance(student_id=student_id, weekday=0, attending=True),
            ]
        )
        set_parent_editing_enabled(session, True)
        set_active_parent_form_year(session, 2025)
        token = create_parent_form_link(session, student_id)

    return engine, sessions, student_id, activity_ids, token


def csrf_from(html: str) -> str:
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def test_parent_form_saves_rankings_and_availability_with_audit():
    engine, sessions, student_id, activity_ids, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            response = client.get(f"/parent/2025/{token}")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert '<html lang="fr">' in response.text
            assert "(année scolaire 2025)" in response.text
            assert 'name="year"' not in response.text
            assert "Alex Example" in response.text
            assert "Art" in response.text and "Chess" in response.text

            response = client.get(f"/parent/2025/{token}")
            csrf_token = csrf_from(response.text)
            with sessions.begin() as session:
                link = session.scalar(select(ParentFormLink))
                csrf_hash = hashlib.sha256(csrf_token.encode()).hexdigest()
                csrf_row = session.scalar(
                    select(ParentFormCsrfToken).where(
                        ParentFormCsrfToken.token_hash == csrf_hash
                    )
                )
                assert link is not None
                assert link.token_hash == hashlib.sha256(token.encode()).hexdigest()
                assert csrf_row is not None
                assert csrf_row.token_hash == csrf_hash
            form = {
                "version": "0",
                "_csrf": csrf_token,
                f"rank_{activity_ids[0]}": "1",
                f"rank_{activity_ids[1]}": "",
                "availability_1_0": "available",
            }
            response = client.post(
                f"/parent/2025/{token}",
                content=urlencode(form),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert response.status_code == 303

        with sessions.begin() as session:
            preferences = list(
                session.scalars(
                    select(ActivityPreference).where(
                        ActivityPreference.student_id == student_id,
                        ActivityPreference.year_id == 2025,
                    )
                )
            )
            overrides = list(
                session.scalars(
                    select(WeekdayAvailability).where(
                        WeekdayAvailability.student_id == student_id,
                        WeekdayAvailability.year_id == 2025,
                    )
                )
            )
            audit = session.scalar(select(ParentFormSubmission))
            revision = session.get(ParentFormRevision, (student_id, 2025))
            assert [(item.activity_id, item.rank) for item in preferences] == [
                (activity_ids[0], 1)
            ]
            assert [
                (item.scholar_period_id, item.weekday, item.available)
                for item in overrides
            ] == [(1, 0, True)]
            assert audit is not None and audit.revision == 1
            assert audit.answers["activity_ranks"] == [
                {"activity_id": str(activity_ids[0]), "rank": 1}
            ]
            assert revision is not None and revision.version == 1
    finally:
        engine.dispose()


def test_stale_submission_is_rejected_and_links_can_be_revoked():
    engine, sessions, student_id, activity_ids, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            initial = client.get(f"/parent/2025/{token}")
            old_csrf = csrf_from(initial.text)
            initial_form = {
                "version": "0",
                "_csrf": old_csrf,
                f"rank_{activity_ids[0]}": "1",
            }
            saved = client.post(
                f"/parent/2025/{token}",
                content=urlencode(initial_form),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert saved.status_code == 303

            fresh = client.get(f"/parent/2025/{token}")
            stale_form = {
                "version": "0",
                "_csrf": csrf_from(fresh.text),
                f"rank_{activity_ids[0]}": "",
            }
            stale = client.post(
                f"/parent/2025/{token}",
                content=urlencode(stale_form),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert stale.status_code == 409
            assert "modifié depuis son ouverture" in stale.text

        with sessions.begin() as session:
            assert session.get(ParentFormRevision, (student_id, 2025)).version == 1
            old_link = session.scalar(
                select(ParentFormLink).where(ParentFormLink.token_hash.is_not(None))
            )
            assert old_link is not None
            assert revoke_parent_form_link(session, student_id) == 1

        with TestClient(create_app(sessions)) as client:
            assert client.get(f"/parent/2025/{token}").status_code == 404
    finally:
        engine.dispose()


def test_parent_editing_is_server_enforced():
    engine, sessions, _, activity_ids, token = create_form_app()
    try:
        with sessions.begin() as session:
            set_parent_editing_enabled(session, False)

        with TestClient(create_app(sessions)) as client:
            page = client.get(f"/parent/2025/{token}")
            assert page.status_code == 200
            assert (
                "saisie des réponses par les parents est actuellement fermée"
                in page.text
            )
            assert 'name="_csrf"' not in page.text
            response = client.post(
                f"/parent/2025/{token}",
                content=urlencode(
                    {
                        "version": "0",
                        "_csrf": "not-a-valid-token",
                        f"rank_{activity_ids[0]}": "1",
                    }
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert response.status_code == 403
    finally:
        engine.dispose()


def test_parent_link_only_opens_for_the_active_school_year():
    engine, sessions, _, _, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            assert client.get(f"/parent/2026/{token}").status_code == 404
            previous = client.get(f"/parent/2025/{token}")
            assert previous.status_code == 200
            old_csrf = csrf_from(previous.text)

            with sessions.begin() as session:
                set_active_parent_form_year(session, 2026)

            assert client.get(f"/parent/2025/{token}").status_code == 404
            stale_url_submit = client.post(
                f"/parent/2025/{token}",
                content=urlencode({"version": "0", "_csrf": old_csrf}),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert stale_url_submit.status_code == 404
            active = client.get(f"/parent/2026/{token}")
            assert active.status_code == 200
            assert "(année scolaire 2026)" in active.text
    finally:
        engine.dispose()
