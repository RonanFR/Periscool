import hashlib
import re
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from periscool.db.models.activities import (
    Activity,
    ScholarPeriod,
    ScholarPeriodDate,
    ScholarYear,
)
from periscool.db.models.base import Base
from periscool.db.models.school import SchoolSettings
from periscool.db.models.student_answers import ActivityPreference, WeekdayAvailability
from periscool.db.models.student_forms import (
    StudentFormCsrfToken,
    StudentFormLink,
    StudentFormRevision,
    StudentFormSettings,
)
from periscool.db.models.students import CanteenAttendance, Student
from periscool.services.school_settings import (
    SchoolYearValidationError,
    get_active_school_year,
    set_active_school_year,
)
from periscool.services.student_forms import (
    StudentFormYearInactive,
    create_student_form_link,
    load_student_form,
    revoke_student_form_link,
    set_form_editing_enabled,
)
from periscool.web.student_forms import create_app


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
                Activity(id=activity_ids[0], year_id=2025, name="Art", duration=60),
                Activity(id=activity_ids[1], year_id=2025, name="Chess", duration=60),
                CanteenAttendance(student_id=student_id, weekday=0, attending=True),
            ]
        )
        set_active_school_year(session, 2025)
        set_form_editing_enabled(session, True)
        token = create_student_form_link(session, student_id)

    return engine, sessions, student_id, activity_ids, token


def csrf_from(html: str) -> str:
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


class FormInputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag != "input" or "name" not in attrs:
            return
        if attrs.get("type") == "hidden" or (
            attrs.get("type") == "radio" and "checked" in attrs
        ):
            self.values[attrs["name"]] = attrs.get("value", "")


def test_submission_with_missing_school_year_reports_unavailable(monkeypatch):
    engine, sessions, _, _, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            page = client.get(f"/forms/{token}")
            csrf_token = csrf_from(page.text)
            original_get = Session.get

            def get_without_year(session, entity, ident, **kwargs):
                if entity is ScholarYear and ident == 2025:
                    return None
                return original_get(session, entity, ident, **kwargs)

            monkeypatch.setattr(Session, "get", get_without_year)
            response = client.post(
                f"/forms/{token}",
                content=urlencode({"version": "0", "_csrf": csrf_token}),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert response.status_code == 404
            assert response.json()["detail"] == (
                "Cette année scolaire n’est pas actuellement accessible."
            )
    finally:
        engine.dispose()


def test_availability_defaults_and_unchanged_submission():
    engine, sessions, student_id, _, token = create_form_app()
    try:
        with sessions.begin() as session:
            session.add_all(
                [
                    ScholarPeriod(year_id=2025, id=2),
                    CanteenAttendance(
                        student_id=student_id, weekday=1, attending=False
                    ),
                    WeekdayAvailability(
                        student_id=student_id,
                        year_id=2025,
                        scholar_period_id=1,
                        weekday=0,
                        available=True,
                    ),
                    WeekdayAvailability(
                        student_id=student_id,
                        year_id=2025,
                        scholar_period_id=1,
                        weekday=3,
                        available=False,
                    ),
                ]
            )
            session.flush()
            form = load_student_form(session, token)
            availability = {
                (info.period_id, info.weekday): info for info in form.availability_info
            }
            assert availability[1, 0].available and availability[1, 0].override is True
            assert (
                not availability[1, 1].available and availability[1, 1].override is None
            )
            assert (
                availability[1, 3].default_available
                and not availability[1, 3].available
            )
            assert availability[2, 3].available and availability[2, 3].override is None

        with TestClient(create_app(sessions)) as client:
            page = client.get(f"/forms/{token}")
            inputs = FormInputs()
            inputs.feed(page.text)
            assert inputs.values["availability_1_0"] == "available"
            assert inputs.values["availability_1_1"] == "inherit"
            assert inputs.values["availability_1_3"] == "unavailable"
            assert inputs.values["availability_2_3"] == "inherit"
            assert "Disponibilité présumée" in page.text
            response = client.post(
                f"/forms/{token}",
                content=urlencode(inputs.values),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert response.status_code == 303

        with sessions.begin() as session:
            overrides = list(session.scalars(select(WeekdayAvailability)))
            assert {
                (row.scholar_period_id, row.weekday, row.available) for row in overrides
            } == {
                (1, 0, True),
                (1, 3, False),
            }
            session.add(
                CanteenAttendance(student_id=student_id, weekday=3, attending=False)
            )
            session.get(CanteenAttendance, (student_id, 0)).attending = False
            session.flush()
            form = load_student_form(session, token)
            availability = {
                (info.period_id, info.weekday): info for info in form.availability_info
            }
            assert availability[
                1, 0
            ].available  # An explicit matching override stays explicit.
            assert not availability[2, 0].available
            assert not availability[2, 3].available
    finally:
        engine.dispose()


@pytest.mark.parametrize("ranks", [(1, 1), (2, 3)])
def test_invalid_activity_ranks_are_rejected(ranks):
    engine, sessions, _, activity_ids, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            page = client.get(f"/forms/{token}")
            response = client.post(
                f"/forms/{token}",
                content=urlencode(
                    {
                        "version": "0",
                        "_csrf": csrf_from(page.text),
                        f"rank_{activity_ids[0]}": str(ranks[0]),
                        f"rank_{activity_ids[1]}": str(ranks[1]),
                    }
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert response.status_code == 422
            assert "Les rangs doivent être uniques" in response.text
        with sessions.begin() as session:
            assert list(session.scalars(select(ActivityPreference))) == []
    finally:
        engine.dispose()


def test_student_form_saves_rankings_and_availability():
    engine, sessions, student_id, activity_ids, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            assert client.get(f"/parent/2025/{token}").status_code == 404
            assert client.get(f"/forms/2025/{token}").status_code == 404
            response = client.get(f"/forms/{token}")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert '<html lang="fr">' in response.text
            assert "(année scolaire 2025)" in response.text
            assert 'name="year"' not in response.text
            assert "Alex Example" in response.text
            assert "Art" in response.text and "Chess" in response.text

            response = client.get(f"/forms/{token}")
            csrf_token = csrf_from(response.text)
            with sessions.begin() as session:
                link = session.scalar(select(StudentFormLink))
                csrf_hash = hashlib.sha256(csrf_token.encode()).hexdigest()
                csrf_row = session.scalar(
                    select(StudentFormCsrfToken).where(
                        StudentFormCsrfToken.token_hash == csrf_hash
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
                f"/forms/{token}",
                content=urlencode(form),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert response.status_code == 303
            assert response.headers["location"] == f"/forms/{token}?saved=1"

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
            revision = session.get(StudentFormRevision, (student_id, 2025))
            assert [(item.activity_id, item.rank) for item in preferences] == [
                (activity_ids[0], 1)
            ]
            assert [
                (item.scholar_period_id, item.weekday, item.available)
                for item in overrides
            ] == [(1, 0, True)]
            assert revision is not None and revision.version == 1
    finally:
        engine.dispose()


def test_subsequent_save_replaces_current_answers():
    engine, sessions, student_id, activity_ids, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            initial = client.get(f"/forms/{token}")
            first = client.post(
                f"/forms/{token}",
                content=urlencode(
                    {
                        "version": "0",
                        "_csrf": csrf_from(initial.text),
                        f"rank_{activity_ids[0]}": "1",
                        "availability_1_0": "available",
                    }
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert first.status_code == 303

            updated = client.get(f"/forms/{token}")
            second = client.post(
                f"/forms/{token}",
                content=urlencode(
                    {
                        "version": "1",
                        "_csrf": csrf_from(updated.text),
                        f"rank_{activity_ids[1]}": "1",
                        "availability_1_0": "inherit",
                    }
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert second.status_code == 303

        with sessions.begin() as session:
            preferences = list(session.scalars(select(ActivityPreference)))
            assert [(item.activity_id, item.rank) for item in preferences] == [
                (activity_ids[1], 1)
            ]
            assert list(session.scalars(select(WeekdayAvailability))) == []
            revision = session.get(StudentFormRevision, (student_id, 2025))
            assert revision is not None and revision.version == 2
    finally:
        engine.dispose()


def test_stale_submission_is_rejected_and_links_can_be_revoked():
    engine, sessions, student_id, activity_ids, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            initial = client.get(f"/forms/{token}")
            old_csrf = csrf_from(initial.text)
            initial_form = {
                "version": "0",
                "_csrf": old_csrf,
                f"rank_{activity_ids[0]}": "1",
            }
            saved = client.post(
                f"/forms/{token}",
                content=urlencode(initial_form),
                headers={"content-type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
            assert saved.status_code == 303

            fresh = client.get(f"/forms/{token}")
            stale_form = {
                "version": "0",
                "_csrf": csrf_from(fresh.text),
                f"rank_{activity_ids[0]}": "",
            }
            stale = client.post(
                f"/forms/{token}",
                content=urlencode(stale_form),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert stale.status_code == 409
            assert "modifié depuis son ouverture" in stale.text

        with sessions.begin() as session:
            assert session.get(StudentFormRevision, (student_id, 2025)).version == 1
            old_link = session.scalar(
                select(StudentFormLink).where(StudentFormLink.token_hash.is_not(None))
            )
            assert old_link is not None
            assert revoke_student_form_link(session, student_id) == 1

        with TestClient(create_app(sessions)) as client:
            assert client.get(f"/forms/{token}").status_code == 404
    finally:
        engine.dispose()


def test_form_editing_is_server_enforced():
    engine, sessions, _, activity_ids, token = create_form_app()
    try:
        with sessions.begin() as session:
            set_form_editing_enabled(session, False)

        with TestClient(create_app(sessions)) as client:
            page = client.get(f"/forms/{token}")
            assert page.status_code == 200
            assert (
                "saisie des réponses par les parents est actuellement fermée"
                in page.text
            )
            assert 'name="_csrf"' not in page.text
            response = client.post(
                f"/forms/{token}",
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


def test_read_only_availability_summary_groups_available_days_by_period():
    engine, sessions, student_id, _, token = create_form_app()
    try:
        with sessions.begin() as session:
            session.add_all(
                [
                    ScholarPeriod(year_id=2025, id=2),
                    ScholarPeriod(year_id=2025, id=3),
                    ScholarPeriodDate(
                        year_id=2025,
                        period_id=1,
                        start_date=date(2025, 9, 1),
                        end_date=date(2025, 10, 17),
                    ),
                    ScholarPeriodDate(
                        year_id=2025,
                        period_id=2,
                        start_date=date(2025, 11, 3),
                        end_date=date(2025, 12, 19),
                    ),
                    ScholarPeriodDate(
                        year_id=2026,
                        period_id=1,
                        start_date=date(2026, 9, 1),
                        end_date=date(2026, 10, 16),
                    ),
                    CanteenAttendance(
                        student_id=student_id, weekday=1, attending=False
                    ),
                    WeekdayAvailability(
                        student_id=student_id,
                        year_id=2025,
                        scholar_period_id=1,
                        weekday=3,
                        available=False,
                    ),
                    *[
                        WeekdayAvailability(
                            student_id=student_id,
                            year_id=2025,
                            scholar_period_id=2,
                            weekday=weekday,
                            available=False,
                        )
                        for weekday in (0, 3, 4)
                    ],
                ]
            )
            set_form_editing_enabled(session, False)

        with TestClient(create_app(sessions)) as client:
            response = client.get(f"/forms/{token}")
            assert response.status_code == 200
            summary = re.sub(
                r"\s+", " ", response.text.split("<h2>Disponibilités</h2>")[1]
            )
            assert "Période 1 (01/09/2025 - 17/10/2025) : lundi, vendredi" in summary
            assert (
                "Période 2 (03/11/2025 - 19/12/2025) : Aucun jour disponible" in summary
            )
            assert (
                "Période 3 (dates non renseignées) : lundi, jeudi, vendredi" in summary
            )
            assert "2026" not in summary
    finally:
        engine.dispose()


def test_active_school_year_and_form_editing_are_independent():
    engine, sessions, student_id, _, token = create_form_app()
    try:
        with sessions.begin() as session:
            session.delete(session.get(StudentFormSettings, 2025))
        with sessions.begin() as session:
            assert get_active_school_year(session) == 2025
            assert revoke_student_form_link(session, student_id) == 1
            token = create_student_form_link(session, student_id)
            set_active_school_year(session, 2025)
            assert session.get(StudentFormSettings, 2025) is None

        with TestClient(create_app(sessions)) as client:
            page = client.get(f"/forms/{token}")
            assert page.status_code == 200
            assert 'name="_csrf"' not in page.text
            response = client.post(
                f"/forms/{token}",
                content=urlencode({"version": "0", "_csrf": "unused"}),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert response.status_code == 403

        with sessions.begin() as session:
            set_form_editing_enabled(session, True)
            set_active_school_year(session, 2026)
            assert session.get(StudentFormSettings, 2025).form_editing_enabled
            assert session.get(StudentFormSettings, 2026) is None
            set_form_editing_enabled(session, False)
            assert get_active_school_year(session) == 2026
    finally:
        engine.dispose()


def test_active_school_year_must_exist():
    engine, sessions, _, _, _ = create_form_app()
    try:
        with sessions.begin() as session:
            with pytest.raises(SchoolYearValidationError):
                set_active_school_year(session, 9999)
            assert get_active_school_year(session) == 2025
    finally:
        engine.dispose()


def test_student_form_links_follow_active_year_and_remain_revoked():
    engine, sessions, student_id, _, token = create_form_app()
    try:
        with TestClient(create_app(sessions)) as client:
            previous = client.get(f"/forms/{token}")
            assert previous.status_code == 200
            old_csrf = csrf_from(previous.text)

            with sessions.begin() as session:
                set_active_school_year(session, 2026)
                new_token = create_student_form_link(session, student_id)

            assert client.get(f"/forms/{token}").status_code == 404
            stale_url_submit = client.post(
                f"/forms/{token}",
                content=urlencode({"version": "0", "_csrf": old_csrf}),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert stale_url_submit.status_code == 404
            active = client.get(f"/forms/{new_token}")
            assert active.status_code == 200
            assert "(année scolaire 2026)" in active.text

            with sessions.begin() as session:
                set_active_school_year(session, 2025)
            assert client.get(f"/forms/{token}").status_code == 200
            assert client.get(f"/forms/{new_token}").status_code == 404

            with sessions.begin() as session:
                replacement = create_student_form_link(session, student_id)
                set_active_school_year(session, 2026)
            assert client.get(f"/forms/{new_token}").status_code == 200
            with sessions.begin() as session:
                set_active_school_year(session, 2025)
            assert client.get(f"/forms/{token}").status_code == 404
            assert client.get(f"/forms/{replacement}").status_code == 200
    finally:
        engine.dispose()


def test_link_management_requires_active_year():
    engine, sessions, student_id, _, _ = create_form_app()
    try:
        with sessions.begin() as session:
            set_active_school_year(session, None)
        with sessions.begin() as session:
            with pytest.raises(StudentFormYearInactive):
                create_student_form_link(session, student_id)
            with pytest.raises(StudentFormYearInactive):
                revoke_student_form_link(session, student_id)
    finally:
        engine.dispose()


def test_link_creation_refreshes_previously_loaded_settings():
    engine, sessions, student_id, _, _ = create_form_app()
    try:
        with sessions() as stale_session:
            assert stale_session.get(SchoolSettings, 1).active_year_id == 2025
            with sessions.begin() as session:
                set_active_school_year(session, 2026)
            create_student_form_link(stale_session, student_id)
            stale_session.commit()
        with sessions() as session:
            links = list(session.scalars(select(StudentFormLink)))
            assert {link.year_id for link in links} == {2025, 2026}
    finally:
        engine.dispose()


def test_unique_non_revoked_link_per_student_and_year():
    engine, sessions, student_id, _, token = create_form_app()
    try:
        with pytest.raises(IntegrityError), sessions.begin() as session:
            session.add(
                StudentFormLink(
                    student_id=student_id,
                    year_id=2025,
                    token_hash="different-hash",
                )
            )
            session.flush()
        with sessions.begin() as session:
            set_active_school_year(session, 2026)
            create_student_form_link(session, student_id)
            links = list(session.scalars(select(StudentFormLink)))
            assert {link.year_id for link in links} == {2025, 2026}
            assert all(link.revoked_at is None for link in links)
        with TestClient(create_app(sessions)) as client:
            assert client.get(f"/forms/{token}").status_code == 404
    finally:
        engine.dispose()


def test_form_paths_are_redacted_after_request_handling():
    engine, sessions, _, _, token = create_form_app()
    observed_paths = []
    app = create_app(sessions)

    @app.middleware("http")
    async def observe_path(request, call_next):
        response = await call_next(request)
        observed_paths.append((request.scope["path"], request.scope["raw_path"]))
        return response

    try:
        with TestClient(app) as client:
            assert client.get(f"/forms/{token}").status_code == 200
            assert client.get(f"/forms/2025/{token}").status_code == 404
        assert observed_paths == [
            ("/forms/[redacted]", b"/forms/%5Bredacted%5D"),
            ("/forms/[redacted]", b"/forms/%5Bredacted%5D"),
        ]
    finally:
        engine.dispose()
