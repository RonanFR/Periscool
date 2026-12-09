import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import deque
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from periscool.db.models.admin import AdminAccount
from periscool.services import admin_auth, admin_school
from periscool.services.admin_csv import (
    HEADERS,
    ImportKind,
    apply_import,
    export_csv,
    preview_import,
    write_csv,
)
from periscool.services.student_forms import (
    create_student_form_link,
    revoke_student_form_link,
    save_admin_student_form,
    set_form_editing_enabled,
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024)


class StudentInput(Input):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    class_name: str = Field(default="", max_length=50)
    canteen: dict[int, StrictBool | None] | None = None
    expected_version: int | None = Field(default=None, ge=0)


class AvailabilityInput(Input):
    period_id: int = Field(ge=1)
    weekday: int
    value: StrictBool | None


class AnswersInput(Input):
    expected_version: int = Field(ge=0)
    activity_ranks: dict[UUID, int]
    availability: list[AvailabilityInput]


class PeriodInput(Input):
    id: int = Field(ge=1)
    debut: str = ""
    fin: str = ""


class ActivityInput(Input):
    id: str = ""
    nom: str = Field(min_length=1, max_length=100)
    duree: int = Field(gt=0)


class YearInput(Input):
    expected_version: int = Field(ge=0)
    periods: list[PeriodInput] = Field(max_length=50)
    activities: list[ActivityInput] = Field(max_length=500)


class EditingInput(Input):
    enabled: StrictBool


class ImportInput(Input):
    kind: ImportKind
    year: int
    text: str


class ImportConfirmation(ImportInput):
    snapshot: str
    ticket: str


class DeleteInput(Input):
    ids: list[UUID] = Field(min_length=1, max_length=1000)


class DeleteConfirmation(DeleteInput):
    snapshot: str
    ticket: str


def get_session(request: Request):
    with request.app.state.session_factory.begin() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session, scope="function")]
bearer = HTTPBearer()


def require_admin(
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
):
    account = admin_auth.authenticate(session, credentials.credentials)
    if account is None:
        raise HTTPException(401, "Connectez-vous avec un compte administrateur.")
    return account


AdminDep = Annotated[AdminAccount, Depends(require_admin)]
router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
auth_router = APIRouter(prefix="/api/admin/auth")
_login_attempts: dict[str, deque[float]] = {}
_login_lock = threading.Lock()
_ticket_secret = secrets.token_bytes(32)


def sign(account_id: str, payload: dict) -> str:
    timestamp = str(int(time.time()))
    data = json.dumps(
        [account_id, timestamp, payload],
        sort_keys=True,
        default=admin_school.json_value,
    )
    return (
        timestamp
        + "."
        + hmac.new(_ticket_secret, data.encode(), hashlib.sha256).hexdigest()
    )


def verify(account_id: str, payload: dict, ticket: str) -> None:
    try:
        timestamp, signature = ticket.split(".")
        age = time.time() - int(timestamp)
    except ValueError:
        raise HTTPException(409, "Confirmation invalide ; recommencez l’aperçu.")
    data = json.dumps(
        [account_id, timestamp, payload],
        sort_keys=True,
        default=admin_school.json_value,
    )
    expected = hmac.new(_ticket_secret, data.encode(), hashlib.sha256).hexdigest()
    if not 0 <= age <= 900 or not hmac.compare_digest(signature, expected):
        raise HTTPException(
            409, "Confirmation expirée ou modifiée ; recommencez l’aperçu."
        )


@auth_router.post("/login")
def login_route(body: Credentials, request: Request, session: SessionDep):
    address = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _login_lock:
        expired = [
            key
            for key, attempts in _login_attempts.items()
            if not attempts or attempts[-1] < now - 300
        ]
        for key in expired:
            del _login_attempts[key]
        if address not in _login_attempts and len(_login_attempts) >= 4096:
            return JSONResponse(
                {"detail": "Trop de tentatives ; réessayez plus tard."}, status_code=429
            )
        attempts = _login_attempts.setdefault(address, deque())
        while attempts and attempts[0] < now - 300:
            attempts.popleft()
        if len(attempts) >= 10:
            return JSONResponse(
                {"detail": "Trop de tentatives ; réessayez plus tard."}, status_code=429
            )
        attempts.append(now)
    token = admin_auth.login(session, body.username, body.password)
    if token is None:
        return JSONResponse(
            {"detail": "Identifiants invalides ou compte indisponible."},
            status_code=401,
        )
    return {"token": token}


@router.get("/me")
def me(account: AdminDep):
    return {"username": account.username}


@router.post("/auth/logout")
def logout_route(
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
):
    admin_auth.logout(session, credentials.credentials)
    return {"logged_out": True}


@router.get("/configuration")
def configuration_route(session: SessionDep):
    return admin_school.configuration(session)


@router.get("/years/{year}")
def year_route(year: int, session: SessionDep):
    return admin_school.year_data(session, year)


@router.post("/years/{year}")
def create_year_route(year: int, session: SessionDep):
    admin_school.create_year(session, year)
    return {"year": year}


@router.post("/years/{year}/activate")
def activate_route(year: int, session: SessionDep):
    admin_school.activate_year(session, year)
    return {"active_year": year}


@router.put("/years/{year}")
def configure_route(year: int, body: YearInput, session: SessionDep):
    admin_school.configure_year(
        session,
        year,
        [row.model_dump() for row in body.periods],
        [row.model_dump() for row in body.activities],
        body.expected_version,
    )
    return admin_school.year_data(session, year)


@router.put("/years/{year}/editing")
def editing_route(year: int, body: EditingInput, session: SessionDep):
    if admin_school.lock_school(session) != year:
        raise HTTPException(403, "Seule l’année active peut être ouverte à la saisie.")
    set_form_editing_enabled(session, body.enabled)
    return {"editing_enabled": body.enabled}


@router.get("/students")
def students_route(session: SessionDep):
    return admin_school.students_data(session)


@router.get("/students/{student_id}/years/{year}")
def detail_route(student_id: UUID, year: int, session: SessionDep):
    return admin_school.student_detail(session, student_id, year)


@router.post("/students")
def new_student_route(body: StudentInput, session: SessionDep):
    student = admin_school.save_student(session, student_id=None, **body.model_dump())
    return {"id": student.id}


@router.put("/students/{student_id}")
def student_route(student_id: UUID, body: StudentInput, session: SessionDep):
    student = admin_school.save_student(
        session, student_id=student_id, **body.model_dump()
    )
    return {"id": student.id, "version": student.version}


@router.put("/students/{student_id}/years/{year}/answers")
def answers_route(student_id: UUID, year: int, body: AnswersInput, session: SessionDep):
    availability = {
        (row.period_id, row.weekday): row.value for row in body.availability
    }
    if len(availability) != len(body.availability):
        raise HTTPException(422, "Les disponibilités contiennent des doublons.")
    version = save_admin_student_form(
        session,
        student_id=student_id,
        year_id=year,
        expected_version=body.expected_version,
        activity_ranks=body.activity_ranks,
        availability=availability,
    )
    return {"version": version}


@router.post("/students/{student_id}/years/{year}/link")
def link_route(student_id: UUID, year: int, session: SessionDep):
    if admin_school.lock_school(session) != year:
        raise HTTPException(403, "Seule l’année active peut recevoir un lien.")
    return {"path": "/forms/" + create_student_form_link(session, student_id)}


@router.delete("/students/{student_id}/years/{year}/link")
def revoke_route(student_id: UUID, year: int, session: SessionDep):
    if admin_school.lock_school(session) != year:
        raise HTTPException(403, "Seule l’année active peut modifier les liens.")
    return {"revoked": revoke_student_form_link(session, student_id)}


@router.post("/imports/preview")
def preview_route(body: ImportInput, session: SessionDep, account: AdminDep):
    admin_school.lock_school(session)
    snapshot = admin_school.snapshot(session)
    result = preview_import(session, body.kind, body.year, body.text)
    payload = {**body.model_dump(), "snapshot": snapshot}
    return {**result, "snapshot": snapshot, "ticket": sign(str(account.id), payload)}


@router.post("/imports/confirm")
def import_route(body: ImportConfirmation, session: SessionDep, account: AdminDep):
    admin_school.lock_school(session)
    verify(str(account.id), body.model_dump(exclude={"ticket"}), body.ticket)
    if admin_school.snapshot(session) != body.snapshot:
        raise HTTPException(409, "Les données ont changé ; recommencez l’aperçu.")
    return apply_import(session, body.kind, body.year, body.text)


@router.post("/students/delete/preview")
def deletion_preview(body: DeleteInput, session: SessionDep, account: AdminDep):
    admin_school.lock_school(session)
    impact = admin_school.delete_impact(session, body.ids)
    snapshot = admin_school.snapshot(session)
    payload = {**body.model_dump(), "snapshot": snapshot}
    return {
        "impact": impact,
        "snapshot": snapshot,
        "ticket": sign(str(account.id), payload),
    }


@router.post("/students/delete/confirm")
def deletion_confirm(body: DeleteConfirmation, session: SessionDep, account: AdminDep):
    admin_school.lock_school(session)
    verify(str(account.id), body.model_dump(exclude={"ticket"}), body.ticket)
    if admin_school.snapshot(session) != body.snapshot:
        raise HTTPException(
            409, "L’impact a changé ; vérifiez à nouveau la suppression."
        )
    admin_school.delete_students(session, body.ids)
    return {"deleted": len(body.ids)}


@router.get("/exports/{kind}/{year}")
def export_route(kind: ImportKind, year: int, session: SessionDep):
    return Response(
        export_csv(session, kind, year),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{kind}-{year}.csv"'},
    )


@router.get("/templates/{kind}")
def template_route(kind: ImportKind):
    return Response(write_csv(HEADERS[kind], []), media_type="text/csv; charset=utf-8")
