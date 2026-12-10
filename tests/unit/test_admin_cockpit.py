import json
import re
from types import SimpleNamespace
from uuid import UUID
from xml.etree import ElementTree

import httpx
import pytest
from fastapi.testclient import TestClient
from flask import g
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from taipy.gui.utils import _getscopeattr

from periscool.db.models.activities import Activity, ScholarPeriod, ScholarYear
from periscool.db.models.admin import AdminAccount, AdminSession
from periscool.db.models.base import Base
from periscool.db.models.school import SchoolSettings
from periscool.db.models.student_answers import ActivityPreference, WeekdayAvailability
from periscool.db.models.student_forms import (
    StudentFormRevision,
    StudentFormSettings,
    utc_now,
)
from periscool.db.models.students import Student
from periscool.services.admin_auth import provision_account
from periscool.services.admin_csv import MAX_BYTES, MAX_ROWS, parse_csv
from periscool.services.student_forms import (
    StudentFormValidationError,
    create_student_form_link,
)
from periscool.web import admin_cockpit
from periscool.web.admin_api import _login_attempts
from periscool.web.cockpit_transport import (
    COOKIE,
    AuthenticatedGui,
    client_scope,
    create_transport,
)
from periscool.web.student_forms import create_app


@pytest.fixture
def cockpit():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def enable_fk(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions.begin() as session:
        session.add_all([ScholarYear(id=2025), ScholarYear(id=2026)])
        session.flush()
        session.add(SchoolSettings(id=1, active_year_id=2026))
        session.add_all([ScholarPeriod(year_id=year, id=1) for year in (2025, 2026)])
        session.add_all(
            [Activity(year_id=year, name="Art", duration=60) for year in (2025, 2026)]
        )
        provision_account(session, "admin", "a-long-test-password")
    _login_attempts.clear()
    try:
        with TestClient(create_app(sessions)) as client:
            token = client.post(
                "/api/admin/auth/login",
                json={"username": "admin", "password": "a-long-test-password"},
            ).json()["token"]
            client.headers["Authorization"] = "Bearer " + token
            yield client, sessions
    finally:
        engine.dispose()


def import_data(client, kind, text, year=2026):
    body = {"kind": kind, "year": year, "text": text}
    preview = client.post("/api/admin/imports/preview", json=body)
    assert preview.status_code == 200, preview.text
    result = client.post(
        "/api/admin/imports/confirm",
        json={
            **body,
            "ticket": preview.json()["ticket"],
            "snapshot": preview.json()["snapshot"],
        },
    )
    assert result.status_code == 200, result.text
    return result.json()


def student(client):
    result = client.post(
        "/api/admin/students",
        json={"first_name": "Élodie", "last_name": "Example", "class_name": "CP"},
    )
    assert result.status_code == 200, result.text
    return result.json()["id"]


def test_authentication_revocation_and_no_public_registration(cockpit):
    client, sessions = cockpit
    token = client.headers.pop("Authorization")
    for path in (
        "/api/admin/students",
        "/api/admin/exports/classes/2026",
        "/api/admin/configuration",
    ):
        assert client.get(path).status_code in (401, 403)
    assert client.post(
        "/api/admin/students", json={"first_name": "A", "last_name": "B"}
    ).status_code in (401, 403)
    assert client.post("/api/admin/auth/register").status_code == 404
    assert (
        client.post(
            "/api/admin/auth/login", json={"username": "admin", "password": "wrong"}
        ).status_code
        == 401
    )
    with sessions() as session:
        assert session.scalar(select(AdminAccount)).failed_attempts == 1
    client.headers["Authorization"] = token
    assert client.post("/api/admin/auth/logout").status_code == 200
    assert client.get("/api/admin/me").status_code == 401
    with sessions() as session:
        assert session.scalar(select(AdminSession)) is None


def test_account_disable_and_expired_sessions(cockpit):
    client, sessions = cockpit
    with sessions.begin() as session:
        login_session = session.scalar(select(AdminSession))
        login_session.expires_at = utc_now()
    assert client.get("/api/admin/me").status_code == 401
    with sessions.begin() as session:
        provision_account(session, "admin", None, disable=True)
    assert (
        client.post(
            "/api/admin/auth/login",
            json={"username": "admin", "password": "a-long-test-password"},
        ).status_code
        == 401
    )


def test_unique_normalized_names_and_last_row_upserts(cockpit):
    client, sessions = cockpit
    text = "prenom;nom;classe\n Élodie ; Example ;CP\nÉLODIE;EXAMPLE;CE1\nOther;Student;CP\n"
    preview = client.post(
        "/api/admin/imports/preview",
        json={"kind": "classes", "year": 2026, "text": text},
    )
    assert preview.json()["counts"] == {"crees": 2, "modifies": 0, "inchanges": 0}
    assert len(preview.json()["warnings"]) == 1
    assert client.get("/api/admin/students").json() == []
    import_data(client, "classes", text)
    assert import_data(client, "classes", text)["counts"]["inchanges"] == 2
    data = client.get("/api/admin/students").json()
    assert data[0]["prenom"] == "ÉLODIE" and data[0]["classe"] == "CE1"
    assert (
        client.post(
            "/api/admin/students", json={"first_name": "élodie", "last_name": "example"}
        ).status_code
        == 422
    )
    with (
        sessions.begin() as session,
        pytest.raises(IntegrityError),
        session.begin_nested(),
    ):
        session.add(Student(first_name="élodie", last_name=" example "))
        session.flush()
    import_data(client, "classes", "prenom,nom,classe\nÉlodie,Example,CM1\n")
    assert len(client.get("/api/admin/students").json()) == 2


def test_separate_imports_preserve_answers_and_inheritance(cockpit):
    client, sessions = cockpit
    sid = student(client)
    import_data(
        client, "classements", "prenom,nom,activite,rang\nélodie,example,ART,1\n"
    )
    import_data(
        client,
        "derogations",
        "prenom,nom,periode,jour,disponibilite\nÉlodie,Example,1,lundi,oui\n",
    )
    import_data(
        client,
        "cantine",
        "prenom,nom,lundi,mardi,jeudi,vendredi\nÉlodie,Example,non,oui,inconnu,non\n",
    )
    detail = client.get(f"/api/admin/students/{sid}/years/2026").json()
    monday = next(row for row in detail["availability_info"] if row["weekday"] == 0)
    assert monday["override"] is True and monday["school_baseline"] is False
    assert detail["activities"][0]["rank"] == 1
    import_data(client, "classes", "prenom,nom,classe\nÉlodie,Example,CE2\n")
    import_data(
        client,
        "derogations",
        "prenom,nom,periode,jour,disponibilite\nÉlodie,Example,1,lundi,heritage\n",
    )
    with sessions() as session:
        assert session.scalar(select(WeekdayAvailability)) is None
        assert session.scalar(select(ActivityPreference)).rank == 1
    assert client.get("/api/admin/students").json()[0]["classe"] == "CE2"


def test_preview_is_bound_to_data_account_and_current_state(cockpit):
    client, _ = cockpit
    sid = student(client)
    body = {
        "kind": "classes",
        "year": 2026,
        "text": "prenom,nom,classe\nÉlodie,Example,CE1\n",
    }
    preview = client.post("/api/admin/imports/preview", json=body).json()
    confirmation = {
        **body,
        "snapshot": preview["snapshot"],
        "ticket": preview["ticket"],
    }
    assert (
        client.post(
            "/api/admin/imports/confirm",
            json={**confirmation, "text": body["text"].replace("CE1", "CM1")},
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/api/admin/students/{sid}",
            json={
                "first_name": "Élodie",
                "last_name": "Example",
                "class_name": "CE2",
                "expected_version": 1,
            },
        ).status_code
        == 200
    )
    assert (
        client.post("/api/admin/imports/confirm", json=confirmation).status_code == 409
    )
    assert client.get("/api/admin/students").json()[0]["classe"] == "CE2"


def test_invalid_import_rolls_back_all_rows_and_limits(cockpit):
    client, _ = cockpit
    body = {
        "kind": "cantine",
        "year": 2026,
        "text": "prenom,nom,lundi,mardi,jeudi,vendredi\nUnknown,Child,oui,oui,oui,oui\n",
    }
    assert client.post("/api/admin/imports/preview", json=body).status_code == 422
    invalid = {
        "kind": "classes",
        "year": 2026,
        "text": "prenom,nom,classe\nA,B,CP\n,Unknown,CP\n",
    }
    assert client.post("/api/admin/imports/preview", json=invalid).status_code == 422
    assert client.get("/api/admin/students").json() == []
    with pytest.raises(StudentFormValidationError, match="2 Mio"):
        parse_csv("classes", "x" * (MAX_BYTES + 1))
    with pytest.raises(StudentFormValidationError, match="10 000"):
        parse_csv("classes", "prenom,nom,classe\n" + "A,B,CP\n" * (MAX_ROWS + 1))


def test_active_year_answers_and_year_local_catalogue(cockpit):
    client, sessions = cockpit
    sid = student(client)
    detail = client.get(f"/api/admin/students/{sid}/years/2026").json()
    old_activity = client.get("/api/admin/years/2025").json()["activities"][0]["id"]
    new_activity = detail["activities"][0]["id"]
    body = {
        "expected_version": detail["version"],
        "activity_ranks": {new_activity: 1},
        "availability": [],
    }
    assert (
        client.put(
            f"/api/admin/students/{sid}/years/2026/answers",
            json={**body, "activity_ranks": {old_activity: 1}},
        ).status_code
        == 422
    )
    # Administrator access does not require an issued parent link or enabled parent editing.
    assert (
        client.put(
            f"/api/admin/students/{sid}/years/2026/answers", json=body
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/api/admin/students/{sid}/years/2026/answers", json=body
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/api/admin/students/{sid}/years/2025/answers", json=body
        ).status_code
        == 403
    )
    assert (
        client.put("/api/admin/years/2025/editing", json={"enabled": True}).status_code
        == 403
    )
    assert (
        client.put("/api/admin/years/2026/editing", json={"enabled": True}).status_code
        == 200
    )
    assert client.post("/api/admin/years/2025/activate").status_code == 200
    with sessions() as session:
        assert session.get(StudentFormSettings, 2026).form_editing_enabled
        assert session.get(StudentFormSettings, 2025) is None
    assert (
        client.get(f"/api/admin/students/{sid}/years/2026").json()["activities"][0][
            "rank"
        ]
        == 1
    )


def test_baseline_update_invalidates_parent_and_admin_revision(cockpit):
    client, sessions = cockpit
    sid = student(client)
    detail = client.get(f"/api/admin/students/{sid}/years/2026").json()
    import_data(
        client,
        "cantine",
        "prenom,nom,lundi,mardi,jeudi,vendredi\nÉlodie,Example,oui,oui,oui,oui\n",
    )
    assert (
        client.put(
            f"/api/admin/students/{sid}/years/2026/answers",
            json={
                "expected_version": detail["version"],
                "activity_ranks": {},
                "availability": [],
            },
        ).status_code
        == 409
    )
    with sessions() as session:
        assert session.scalar(select(StudentFormRevision)).version > detail["version"]


def test_confirmed_deletion_cleans_historical_answers_and_links(cockpit):
    client, sessions = cockpit
    sid = student(client)
    with sessions.begin() as session:
        activity = session.scalar(select(Activity).where(Activity.year_id == 2025))
        session.add(
            ActivityPreference(
                student_id=UUID(sid), year_id=2025, activity_id=activity.id, rank=1
            )
        )
        create_student_form_link(session, UUID(sid))
    preview = client.post("/api/admin/students/delete/preview", json={"ids": [sid]})
    assert preview.status_code == 200
    assert preview.json()["impact"]["classements"] == 1
    assert preview.json()["impact"]["liens"] == 1
    assert (
        client.post(
            "/api/admin/students/delete/confirm",
            json={
                "ids": [sid],
                "snapshot": preview.json()["snapshot"],
                "ticket": "invalid",
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/admin/students/delete/confirm",
            json={
                "ids": [sid],
                "snapshot": preview.json()["snapshot"],
                "ticket": preview.json()["ticket"],
            },
        ).status_code
        == 200
    )
    assert client.get("/api/admin/students").json() == []
    with sessions() as session:
        assert session.scalar(select(ActivityPreference)) is None


def test_export_formula_safety_and_round_trip(cockpit):
    client, _ = cockpit
    client.post(
        "/api/admin/students",
        json={"first_name": "=SUM(A1)", "last_name": "'Example", "class_name": "CP"},
    )
    text = client.get("/api/admin/exports/classes/2026").text
    assert "'=SUM(A1)" in text and "''Example" in text
    assert import_data(client, "classes", text)["counts"]["inchanges"] == 1


def mock_transport(request):
    if request.url.path.endswith("/auth/login"):
        return httpx.Response(200, json={"token": "session-one"})
    token = request.headers.get("Authorization")
    if token in ("Bearer session-one", "Bearer session-two"):
        return httpx.Response(200, json={"username": token})
    return httpx.Response(401, json={"detail": "Connectez-vous."})


def test_guarded_table_callbacks_receive_taipy_arguments(monkeypatch):
    gui = AuthenticatedGui("Test")
    state = SimpleNamespace(
        configurable=True,
        activities={"id": ["art", "music"], "nom": ["Art", "Music"], "duree": [60, 45]},
    )
    monkeypatch.setattr(gui, "_Gui__state", state)
    gui._call_function_with_state(
        admin_cockpit.edit_cell,
        ["activities", {"col": "duree", "index": 0, "value": 90}],
    )
    assert state.activities["duree"] == [90, 45]
    gui._call_function_with_state(
        admin_cockpit.remove_activity, ["activities", {"index": 1}]
    )
    assert state.activities == {"id": ["art"], "nom": ["Art"], "duree": [90]}


def test_student_rows_can_be_selected_opened_and_deselected(cockpit, monkeypatch):
    client, _ = cockpit
    first_id = student(client)
    second_id = client.post(
        "/api/admin/students",
        json={"first_name": "Zoé", "last_name": "Example", "class_name": "CE1"},
    ).json()["id"]

    def call_api(method, path, body=None):
        response = client.request(method, "/api/admin" + path, json=body)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(admin_cockpit, "api", call_api)
    gui = AuthenticatedGui(admin_cockpit.build_page())
    gui._set_frame(admin_cockpit.MODULE_FRAME)
    gui.run(run_server=False, single_client=False)
    with (
        gui.get_flask_app().test_request_context("/?client_id=selection-test"),
        gui._set_locals_context(admin_cockpit.__name__),
    ):
        g.client_id = "selection-test"
        gui._bindings()._get_or_create_scope(g.client_id)
        page = gui._get_page(gui._get_root_page_name())
        page.render(gui)
        tables = [
            ElementTree.fromstring(tag[:-1] + "/>").attrib
            for tag in re.findall(r"<Table\b[^>]*>", page._rendered_jsx)
        ]
        assert any(table.get("onAction") == "select_student" for table in tables)

        state = gui._Gui__state
        admin_cockpit.initialize(state)
        first = state.students["id"].index(first_id)
        second = state.students["id"].index(second_id)
        gui._call_function_with_state(
            admin_cockpit.select_student, ["students", {"index": first}]
        )
        assert state.selection == [first]
        gui._call_function_with_state(admin_cockpit.open_student, ["button", {}])
        assert state.student_id == first_id
        assert state.first_name == "Élodie"

        state.delete_ticket = "previous-preview"
        gui._call_function_with_state(
            admin_cockpit.select_student, ["students", {"index": second}]
        )
        assert state.selection == [first, second]
        assert state.delete_ticket == ""
        gui._call_function_with_state(
            admin_cockpit.select_student, ["students", {"index": first}]
        )
        assert state.selection == [second]


def test_open_student_explains_missing_selection_or_year(monkeypatch):
    notifications = []
    monkeypatch.setattr(
        admin_cockpit,
        "notify",
        lambda state, level, message: notifications.append((level, message)),
    )
    state = SimpleNamespace(selection=[], selected_year="")
    admin_cockpit.open_student(state)
    state.selection = [0, 1]
    admin_cockpit.open_student(state)
    state.selection = [0]
    admin_cockpit.open_student(state)
    assert notifications == [
        ("error", "Cliquez sur un seul élève dans la liste."),
        ("error", "Cliquez sur un seul élève dans la liste."),
        ("error", "Sélectionnez une année."),
    ]


def test_configuration_tables_keep_text_types_and_values_after_save(
    cockpit, monkeypatch
):
    client, _ = cockpit

    def call_api(method, path, body=None):
        response = client.request(method, "/api/admin" + path, json=body)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(admin_cockpit, "api", call_api)
    gui = AuthenticatedGui(admin_cockpit.build_page())
    gui._set_frame(admin_cockpit.MODULE_FRAME)
    gui.run(run_server=False, single_client=False)
    with (
        gui.get_flask_app().test_request_context("/?client_id=configuration-test"),
        gui._set_locals_context(admin_cockpit.__name__),
    ):
        g.client_id = "configuration-test"
        gui._bindings()._get_or_create_scope(g.client_id)
        page = gui._get_page(gui._get_root_page_name())
        page.render(gui)
        tables = [
            ElementTree.fromstring(tag[:-1] + "/>").attrib
            for tag in re.findall(r"<Table\b[^>]*>", page._rendered_jsx)
        ]

        def table_columns(column):
            table = next(
                table
                for table in tables
                if table.get("onEdit") == "edit_cell"
                and column in json.loads(table["defaultColumns"])
            )
            if "columns" in table:
                return json.loads(_getscopeattr(gui, table["columns"][2:-2]))
            return json.loads(table["defaultColumns"])

        state = gui._Gui__state
        state.selected_year = state.active_year = "2026"
        admin_cockpit.refresh_year(state)
        admin_cockpit.add_activity(state)
        assert table_columns("debut")["debut"]["type"] == "object"
        assert table_columns("fin")["fin"]["type"] == "object"
        assert table_columns("nom")["nom"]["type"] == "object"
        assert table_columns("duree")["duree"]["type"] == "int"
        for table, column, index, value in (
            ("periods", "debut", 0, "2026-09-01"),
            ("periods", "fin", 0, "2026-12-18"),
            ("activities", "nom", 1, "Chess club"),
            ("activities", "duree", 1, 90),
        ):
            gui._call_function_with_state(
                admin_cockpit.edit_cell,
                [table, {"col": column, "index": index, "value": value}],
            )
        gui._call_function_with_state(admin_cockpit.save_configuration)
        saved = client.get("/api/admin/years/2026").json()
        assert saved["periods"] == [
            {"id": 1, "debut": "2026-09-01", "fin": "2026-12-18"}
        ]
        assert state.periods["debut"] == ["2026-09-01"]
        assert state.periods["fin"] == ["2026-12-18"]
        assert state.activities["nom"] == ["Art", "Chess club"]
        assert state.activities["duree"] == [60, 90]
        assert saved["activities"][1]["nom"] == "Chess club"
        assert table_columns("debut")["debut"]["type"] == "object"
        assert table_columns("nom")["nom"]["type"] == "object"


def test_guarded_button_callback_ignores_taipy_event_arguments(monkeypatch):
    gui = AuthenticatedGui("Test")
    state = SimpleNamespace(activities={"id": [], "nom": [], "duree": []})
    monkeypatch.setattr(gui, "_Gui__state", state)
    gui._call_function_with_state(admin_cockpit.add_activity, ["button", {}])
    assert state.activities["duree"] == [60]


def test_guarded_table_callback_reports_validation_errors(monkeypatch):
    gui = AuthenticatedGui("Test")
    state = SimpleNamespace(configurable=False)
    monkeypatch.setattr(gui, "_Gui__state", state)
    notifications = []
    monkeypatch.setattr(
        admin_cockpit,
        "notify",
        lambda state, level, message: notifications.append((level, message)),
    )
    gui._call_function_with_state(
        admin_cockpit.edit_cell,
        ["activities", {"col": "duree", "index": 0, "value": 90}],
    )
    assert notifications == [
        ("error", "La configuration de cette année est en consultation uniquement.")
    ]


@pytest.mark.parametrize(
    "path", ["/imports/classes/2026", "/imports/cantine/2026", "/logout"]
)
def test_transport_recreates_missing_csrf_session_for_authenticated_forms(path):
    with httpx.Client(
        base_url="http://api", transport=httpx.MockTransport(mock_transport)
    ) as client:
        app = create_transport(
            client, secret="x" * 32, origin="http://127.0.0.1:5000", secure=False
        )
        browser = app.test_client()
        browser.set_cookie(COOKIE, "session-one")
        page = browser.get(path)
        assert page.status_code == 200
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        assert csrf
        assert csrf in browser.get(path).text
        assert browser.post(path).status_code == 403
        assert browser.post(path, data={"csrf": "invalid"}).status_code == 403
        response = browser.post(path, data={"csrf": csrf})
        if path == "/logout":
            assert response.status_code == 302
            assert response.headers["Location"] == "/login"
        else:
            assert response.status_code == 422
            assert "Sélectionnez un fichier CSV." in response.text


def test_transport_requires_cookie_origin_and_owns_http_scope():
    with httpx.Client(
        base_url="http://api", transport=httpx.MockTransport(mock_transport)
    ) as client:
        app = create_transport(
            client, secret="x" * 32, origin="http://127.0.0.1:5000", secure=False
        )

        @app.get("/private")
        def private():
            return "private"

        browser = app.test_client()
        assert browser.get("/private").status_code == 302
        page = browser.get("/login")
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        assert (
            browser.post(
                "/login", data={"username": "admin", "password": "password"}
            ).status_code
            == 403
        )
        response = browser.post(
            "/login", data={"csrf": csrf, "username": "admin", "password": "password"}
        )
        assert "HttpOnly" in response.headers["Set-Cookie"]
        assert browser.get("/private").status_code == 200
        assert (
            browser.get("/private?client_id=" + client_scope("session-two")).status_code
            == 403
        )
        assert (
            browser.get("/private", headers={"Origin": "http://evil.test"}).status_code
            == 403
        )
        assert browser.post("/logout").status_code == 403


@pytest.mark.parametrize(
    "stored_id",
    ["", "20261210141946000000-0.123", client_scope("session-two")],
)
def test_websocket_handshake_replaces_stored_id_with_authenticated_scope(
    monkeypatch, stored_id
):
    with httpx.Client(
        base_url="http://api", transport=httpx.MockTransport(mock_transport)
    ) as client:
        app = create_transport(
            client, secret="x" * 32, origin="http://127.0.0.1:5000", secure=False
        )
        gui = AuthenticatedGui("Test", flask=app)
        gui.api_client = client
        gui.origin = "http://127.0.0.1:5000"
        delivered = []
        sent_ids = []
        monkeypatch.setattr(
            "taipy.gui.Gui._manage_message",
            lambda self, kind, message: delivered.append((kind, message)),
        )
        monkeypatch.setattr(gui, "_send_ws_id", sent_ids.append)
        message = {
            "type": "ID",
            "name": "TaipyClientId",
            "client_id": stored_id,
            "payload": stored_id,
            "ack_id": "handshake-ack",
        }
        with app.test_request_context(headers={"Cookie": COOKIE + "=session-one"}):
            gui._manage_message("ID", message)
        expected = client_scope("session-one")
        assert delivered == [
            ("ID", {**message, "client_id": expected, "payload": expected})
        ]
        assert sent_ids == [expected]
        assert message["client_id"] == stored_id


def test_websocket_rejects_another_clients_scope_and_missing_credentials(monkeypatch):
    with httpx.Client(
        base_url="http://api", transport=httpx.MockTransport(mock_transport)
    ) as client:
        app = create_transport(
            client, secret="x" * 32, origin="http://127.0.0.1:5000", secure=False
        )
        gui = AuthenticatedGui("Test", flask=app)
        gui.api_client = client
        gui.origin = "http://127.0.0.1:5000"
        delivered = []
        monkeypatch.setattr(
            "taipy.gui.Gui._manage_message",
            lambda self, kind, message: delivered.append(message),
        )
        with app.test_request_context(headers={"Cookie": COOKIE + "=session-one"}):
            from werkzeug.exceptions import Forbidden

            with pytest.raises(Forbidden):
                gui._manage_message(
                    "U", {"client_id": client_scope("session-two"), "payload": {}}
                )
            gui._manage_message(
                "U", {"client_id": client_scope("session-one"), "payload": {}}
            )
        assert len(delivered) == 1
        from periscool.web.cockpit_transport import ApiError

        with app.test_request_context(), pytest.raises(ApiError):
            gui._manage_message(
                "U", {"client_id": client_scope("session-one"), "payload": {}}
            )
        with app.test_request_context(), pytest.raises(ApiError):
            gui._manage_message("ID", {"client_id": "", "payload": ""})
        assert len(delivered) == 1
