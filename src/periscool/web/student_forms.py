from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from periscool.db.session import create_db_engine, create_session_factory
from periscool.services.student_forms import (
    AvailabilityValue,
    StudentFormData,
    StudentFormEditingDisabled,
    StudentFormNotFound,
    StudentFormStaleSubmission,
    StudentFormValidationError,
    StudentFormYearInactive,
    load_student_form,
    save_student_form,
)
from periscool.web.admin_api import auth_router
from periscool.web.admin_api import router as admin_router

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


@dataclass(frozen=True)
class SubmissionOutcome:
    form: StudentFormData | None = None
    error: str | None = None
    status_code: int = 303


def create_app(
    session_factory: sessionmaker[Session] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = None
        if session_factory is None:
            engine = create_db_engine()
            app.state.session_factory = create_session_factory(engine)
        else:
            app.state.session_factory = session_factory
        try:
            yield
        finally:
            if engine is not None:
                engine.dispose()

    app = FastAPI(lifespan=lifespan)
    app.include_router(auth_router)
    app.include_router(admin_router)

    @app.exception_handler(StudentFormValidationError)
    async def admin_validation_error(
        request: Request, error: StudentFormValidationError
    ):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(StudentFormStaleSubmission)
    async def admin_stale_error(request: Request, error: StudentFormStaleSubmission):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(StudentFormYearInactive)
    async def admin_year_error(request: Request, error: StudentFormYearInactive):
        from fastapi.responses import JSONResponse

        return JSONResponse(
            {"detail": "Cette année est en consultation uniquement."}, status_code=403
        )

    @app.exception_handler(StudentFormNotFound)
    async def admin_student_not_found(request: Request, error: StudentFormNotFound):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": "Élève introuvable."}, status_code=404)

    @app.middleware("http")
    async def secure_student_forms(request: Request, call_next):
        if request.url.path.startswith("/api/admin"):
            from fastapi.responses import JSONResponse

            received = 0
            chunks = []
            async for chunk in request.stream():
                received += len(chunk)
                if received > 2 * 1024 * 1024 + 65536:
                    return JSONResponse(
                        {"detail": "La requête dépasse la taille autorisée."},
                        status_code=413,
                    )
                chunks.append(chunk)
            request._body = b"".join(chunks)
        response = await call_next(request)
        if request.url.path.startswith("/api/admin"):
            response.headers["Cache-Control"] = "no-store"
        if request.url.path.startswith("/forms/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            request.scope["path"] = "/forms/[redacted]"
            request.scope["raw_path"] = b"/forms/%5Bredacted%5D"
        return response

    @app.get("/forms/{token}", response_class=HTMLResponse)
    async def show_student_form(
        request: Request,
        token: str,
    ) -> HTMLResponse:
        try:
            form = await run_in_threadpool(
                _load_form, request.app.state.session_factory, token
            )
        except StudentFormNotFound:
            raise HTTPException(status_code=404, detail="Formulaire introuvable.")
        except StudentFormYearInactive:
            raise HTTPException(
                status_code=404,
                detail="Cette année scolaire n’est pas actuellement accessible.",
            )
        except StudentFormValidationError as error:
            raise HTTPException(status_code=400, detail=str(error))
        return _render(
            request,
            token,
            form,
            saved=request.query_params.get("saved") == "1",
        )

    @app.post(
        "/forms/{token}",
        response_class=HTMLResponse,
        response_model=None,
    )
    async def save_student_form_route(
        request: Request,
        token: str,
    ) -> HTMLResponse | RedirectResponse:
        if not request.headers.get("content-type", "").startswith(
            "application/x-www-form-urlencoded"
        ):
            raise HTTPException(
                status_code=415,
                detail="Le formulaire doit être envoyé au format attendu.",
            )
        try:
            body = (await request.body()).decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=400, detail="L’encodage du formulaire est invalide."
            )
        fields = parse_qs(body, keep_blank_values=True)
        try:
            expected_version = _required_int(fields, "version")
            csrf_token = _required_single(fields, "_csrf")
            activity_ranks, availability = _parse_answers(fields)
            outcome = await run_in_threadpool(
                _save_in_transaction,
                request.app.state.session_factory,
                token,
                csrf_token,
                expected_version,
                activity_ranks,
                availability,
            )
        except StudentFormNotFound:
            raise HTTPException(status_code=404, detail="Formulaire introuvable.")
        except StudentFormYearInactive:
            raise HTTPException(
                status_code=404,
                detail="Cette année scolaire n’est pas actuellement accessible.",
            )
        except StudentFormEditingDisabled:
            raise HTTPException(
                status_code=403,
                detail="La saisie des réponses par les parents est actuellement fermée.",
            )
        except StudentFormValidationError as error:
            if "expected_version" not in locals():
                raise HTTPException(status_code=422, detail=str(error))
            form = await run_in_threadpool(
                _load_form, request.app.state.session_factory, token
            )
            return _render(request, token, form, error=str(error), status_code=422)
        if outcome.form is not None:
            return _render(
                request,
                token,
                outcome.form,
                error=outcome.error,
                status_code=outcome.status_code,
            )
        return RedirectResponse(url=f"/forms/{token}?saved=1", status_code=303)

    return app


def _required_single(fields: dict[str, list[str]], name: str) -> str:
    values = fields.get(name, [])
    if len(values) != 1:
        raise StudentFormValidationError(
            f"Fournissez une seule valeur pour « {name} »."
        )
    return values[0]


def _required_int(fields: dict[str, list[str]], name: str) -> int:
    value = _required_single(fields, name)
    try:
        return int(value)
    except ValueError:
        raise StudentFormValidationError(
            f"La valeur « {name} » doit être un nombre entier."
        )


def _parse_answers(
    fields: dict[str, list[str]],
) -> tuple[dict[UUID, int], dict[tuple[int, int], AvailabilityValue]]:
    allowed_fields = {"version", "_csrf"}
    activity_ranks = {}
    availability = {}
    for name in fields:
        value = _required_single(fields, name)
        if name.startswith("rank_"):
            try:
                activity_id = UUID(name.removeprefix("rank_"))
            except ValueError:
                raise StudentFormValidationError("Un choix d’activité est invalide.")
            if value:
                try:
                    activity_ranks[activity_id] = int(value)
                except ValueError:
                    raise StudentFormValidationError("Un rang d’activité est invalide.")
        elif name.startswith("availability_"):
            parts = name.removeprefix("availability_").split("_")
            if len(parts) != 2:
                raise StudentFormValidationError(
                    "Un choix de disponibilité est invalide."
                )
            try:
                period_id, weekday = (int(part) for part in parts)
            except ValueError:
                raise StudentFormValidationError(
                    "Un choix de disponibilité est invalide."
                )
            values = {
                "inherit": None,
                "available": True,
                "unavailable": False,
            }
            if value not in values:
                raise StudentFormValidationError(
                    "Un choix de disponibilité est invalide."
                )
            availability[(period_id, weekday)] = values[value]
        elif name not in allowed_fields:
            raise StudentFormValidationError("Le formulaire contient un champ inconnu.")
    return activity_ranks, availability


def _load_form(session_factory: sessionmaker[Session], token: str) -> StudentFormData:
    with session_factory.begin() as session:
        return load_student_form(session, token)


def _save_in_transaction(
    session_factory: sessionmaker[Session],
    token: str,
    csrf_token: str,
    expected_version: int,
    activity_ranks: dict[UUID, int],
    availability: dict[tuple[int, int], AvailabilityValue],
) -> SubmissionOutcome:
    with session_factory.begin() as session:
        try:
            save_student_form(
                session,
                token=token,
                csrf_token=csrf_token,
                expected_version=expected_version,
                activity_ranks=activity_ranks,
                availability=availability,
            )
        except StudentFormStaleSubmission as error:
            return SubmissionOutcome(
                form=load_student_form(session, token),
                error=str(error),
                status_code=409,
            )
        except StudentFormValidationError as error:
            return SubmissionOutcome(
                form=load_student_form(session, token),
                error=str(error),
                status_code=422,
            )
    return SubmissionOutcome()


def _render(
    request: Request,
    token: str,
    form: StudentFormData,
    *,
    saved: bool = False,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="student_form.html",
        context={"form": form, "token": token, "saved": saved, "error": error},
        status_code=status_code,
    )


app = create_app()
