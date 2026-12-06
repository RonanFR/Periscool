from dataclasses import dataclass
from datetime import timedelta
import hashlib
import secrets
from typing import TypeAlias
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from periscool.db.models.activities import Activity, ScholarPeriod, ScholarYear
from periscool.db.models.parent_forms import (
    ParentFormCsrfToken,
    ParentFormLink,
    ParentFormRevision,
    ParentFormSettings,
    ParentFormSubmission,
    utc_now,
)
from periscool.db.models.students import CanteenAttendance, Student
from periscool.db.models.wishes import ActivityPreference, WeekdayAvailability

AvailabilityValue: TypeAlias = bool | None
WEEKDAYS = ((0, "lundi"), (1, "mardi"), (3, "jeudi"), (4, "vendredi"))
CSRF_TOKEN_LIFETIME = timedelta(hours=2)


class ParentFormNotFound(Exception):
    pass


class ParentFormYearInactive(Exception):
    pass


class ParentFormEditingDisabled(Exception):
    pass


class ParentFormStaleSubmission(Exception):
    pass


class ParentFormValidationError(Exception):
    pass


@dataclass(frozen=True)
class ActivityChoice:
    id: UUID
    name: str
    rank: int | None


@dataclass(frozen=True)
class AvailabilityCell:
    period_id: int
    weekday: int
    weekday_name: str
    override: AvailabilityValue
    school_baseline: bool | None

    @property
    def form_value(self) -> str:
        if self.override is None:
            return "inherit"
        return "available" if self.override else "unavailable"

    @property
    def baseline_label(self) -> str:
        if self.school_baseline is None:
            return "Aucune présence habituelle enregistrée"
        return (
            "Présence habituelle : oui"
            if self.school_baseline
            else "Présence habituelle : non"
        )


@dataclass(frozen=True)
class ParentFormData:
    student_name: str
    year_id: int
    version: int
    activities: list[ActivityChoice]
    periods: list[int]
    availability_cells: list[AvailabilityCell]
    editing_enabled: bool
    csrf_token: str | None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_parent_form_link(session: Session, student_id: UUID) -> str:
    """Create the child's sole active parent link and return its raw token once."""
    if session.get(Student, student_id) is None:
        raise ParentFormNotFound

    now = utc_now()
    session.execute(
        update(ParentFormLink)
        .where(
            ParentFormLink.student_id == student_id,
            ParentFormLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    token = secrets.token_urlsafe(32)
    session.add(
        ParentFormLink(
            student_id=student_id,
            token_hash=_token_hash(token),
            created_at=now,
        )
    )
    session.flush()
    return token


def revoke_parent_form_link(session: Session, student_id: UUID) -> int:
    result = session.execute(
        update(ParentFormLink)
        .where(
            ParentFormLink.student_id == student_id,
            ParentFormLink.revoked_at.is_(None),
        )
        .values(revoked_at=utc_now())
    )
    return result.rowcount or 0


def set_parent_editing_enabled(session: Session, enabled: bool) -> None:
    settings = session.get(ParentFormSettings, 1)
    if settings is None:
        session.add(ParentFormSettings(id=1, parent_editing_enabled=enabled))
    else:
        settings.parent_editing_enabled = enabled
    session.flush()


def set_active_parent_form_year(session: Session, year_id: int | None) -> None:
    if year_id is not None and session.get(ScholarYear, year_id) is None:
        raise ParentFormValidationError("Choisissez une année scolaire configurée.")

    settings = session.get(ParentFormSettings, 1)
    if settings is None:
        settings = ParentFormSettings(
            id=1,
            active_year_id=year_id,
            parent_editing_enabled=False,
        )
        session.add(settings)
    else:
        settings.active_year_id = year_id
    session.flush()


def load_parent_form(
    session: Session, token: str, year_id: int
) -> ParentFormData:
    link = _active_link(session, token)
    student = session.get(Student, link.student_id)
    if student is None:
        raise ParentFormNotFound

    settings = session.get(ParentFormSettings, 1)
    if settings is None or settings.active_year_id != year_id:
        raise ParentFormYearInactive
    if session.get(ScholarYear, year_id) is None:
        raise ParentFormYearInactive

    editing_enabled = bool(settings and settings.parent_editing_enabled)
    csrf_token: str | None = None
    revision = session.get(ParentFormRevision, (link.student_id, year_id))
    if revision is None:
        revision = ParentFormRevision(
            student_id=link.student_id, year_id=year_id, version=0
        )
        session.add(revision)
        session.flush()

    activities: list[ActivityChoice] = []
    periods: list[int] = []
    availability_cells: list[AvailabilityCell] = []

    ranks = {
        preference.activity_id: preference.rank
        for preference in session.scalars(
            select(ActivityPreference).where(
                ActivityPreference.student_id == link.student_id,
                ActivityPreference.year_id == year_id,
            )
        )
    }
    activities = [
        ActivityChoice(activity.id, activity.name, ranks.get(activity.id))
        for activity in session.scalars(
            select(Activity).order_by(Activity.name, Activity.id)
        )
    ]

    periods = list(
        session.scalars(
            select(ScholarPeriod.id)
            .where(ScholarPeriod.year_id == year_id)
            .order_by(ScholarPeriod.id)
        )
    )
    overrides = {
        (row.scholar_period_id, row.weekday): row.available
        for row in session.scalars(
            select(WeekdayAvailability).where(
                WeekdayAvailability.student_id == link.student_id,
                WeekdayAvailability.year_id == year_id,
            )
        )
    }
    baselines = {
        row.weekday: row.attending
        for row in session.scalars(
            select(CanteenAttendance).where(
                CanteenAttendance.student_id == link.student_id
            )
        )
    }
    availability_cells = [
        AvailabilityCell(
            period_id=period_id,
            weekday=weekday,
            weekday_name=weekday_name,
            override=overrides.get((period_id, weekday)),
            school_baseline=baselines.get(weekday),
        )
        for period_id in periods
        for weekday, weekday_name in WEEKDAYS
    ]

    if editing_enabled:
        csrf_token = _issue_csrf_token(session, link.id)

    return ParentFormData(
        student_name=f"{student.first_name} {student.last_name}",
        year_id=year_id,
        version=revision.version,
        activities=activities,
        periods=periods,
        availability_cells=availability_cells,
        editing_enabled=editing_enabled,
        csrf_token=csrf_token,
    )


def save_parent_form(
    session: Session,
    *,
    token: str,
    csrf_token: str,
    year_id: int,
    expected_version: int,
    activity_ranks: dict[UUID, int],
    availability: dict[tuple[int, int], AvailabilityValue],
) -> int:
    link = _active_link(session, token)
    settings = session.scalar(
        select(ParentFormSettings)
        .where(ParentFormSettings.id == 1)
        .with_for_update()
    )
    if settings is None or settings.active_year_id != year_id:
        raise ParentFormYearInactive
    if settings is None or not settings.parent_editing_enabled:
        raise ParentFormEditingDisabled
    if expected_version < 0:
        raise ParentFormValidationError("La version du formulaire est invalide.")

    if session.get(ScholarYear, year_id) is None:
        raise ParentFormValidationError("Choisissez une année scolaire configurée.")

    activity_ids = set(
        session.scalars(select(Activity.id))
    )
    if set(activity_ranks) - activity_ids:
        raise ParentFormValidationError(
            "Une ou plusieurs activités sélectionnées ne sont pas disponibles."
        )
    ranks = list(activity_ranks.values())
    if any(rank < 1 for rank in ranks) or sorted(ranks) != list(range(1, len(ranks) + 1)):
        raise ParentFormValidationError(
            "Les rangs doivent être uniques et se suivre à partir de 1."
        )

    period_ids = set(
        session.scalars(
            select(ScholarPeriod.id).where(ScholarPeriod.year_id == year_id)
        )
    )
    weekday_ids = {weekday for weekday, _ in WEEKDAYS}
    for period_id, weekday in availability:
        if period_id not in period_ids or weekday not in weekday_ids:
            raise ParentFormValidationError("Un choix de disponibilité est invalide.")

    csrf_row = session.scalar(
        select(ParentFormCsrfToken).where(
            ParentFormCsrfToken.parent_form_link_id == link.id,
            ParentFormCsrfToken.token_hash == _token_hash(csrf_token),
            ParentFormCsrfToken.expires_at > utc_now(),
        )
    )
    if csrf_row is None:
        raise ParentFormValidationError(
            "Le formulaire a expiré. Rechargez-le avant d’enregistrer vos réponses."
        )
    session.delete(csrf_row)

    revision = session.get(ParentFormRevision, (link.student_id, year_id))
    if revision is None or revision.version != expected_version:
        raise ParentFormStaleSubmission(
            "Le formulaire a été modifié depuis son ouverture. Rechargez-le avant d’enregistrer vos réponses."
        )

    result = session.execute(
        update(ParentFormRevision)
        .where(
            ParentFormRevision.student_id == link.student_id,
            ParentFormRevision.year_id == year_id,
            ParentFormRevision.version == expected_version,
        )
        .values(version=expected_version + 1)
    )
    if result.rowcount != 1:
        raise ParentFormStaleSubmission(
            "Le formulaire a été modifié depuis son ouverture. Rechargez-le avant d’enregistrer vos réponses."
        )

    session.execute(
        delete(ActivityPreference).where(
            ActivityPreference.student_id == link.student_id,
            ActivityPreference.year_id == year_id,
        )
    )
    session.execute(
        delete(WeekdayAvailability).where(
            WeekdayAvailability.student_id == link.student_id,
            WeekdayAvailability.year_id == year_id,
        )
    )
    session.add_all(
        ActivityPreference(
            student_id=link.student_id,
            year_id=year_id,
            activity_id=activity_id,
            rank=rank,
        )
        for activity_id, rank in activity_ranks.items()
    )
    session.add_all(
        WeekdayAvailability(
            student_id=link.student_id,
            year_id=year_id,
            scholar_period_id=period_id,
            weekday=weekday,
            available=available,
        )
        for (period_id, weekday), available in availability.items()
        if available is not None
    )

    new_version = expected_version + 1
    session.add(
        ParentFormSubmission(
            parent_form_link_id=link.id,
            year_id=year_id,
            revision=new_version,
            answers={
                "activity_ranks": [
                    {"activity_id": str(activity_id), "rank": rank}
                    for activity_id, rank in sorted(
                        activity_ranks.items(), key=lambda item: item[1]
                    )
                ],
                "availability_overrides": [
                    {
                        "period_id": period_id,
                        "weekday": weekday,
                        "available": available,
                    }
                    for (period_id, weekday), available in sorted(
                        availability.items()
                    )
                ],
            },
        )
    )
    session.flush()
    return new_version


def _active_link(session: Session, token: str) -> ParentFormLink:
    link = session.scalar(
        select(ParentFormLink).where(
            ParentFormLink.token_hash == _token_hash(token),
            ParentFormLink.revoked_at.is_(None),
        )
    )
    if link is None:
        raise ParentFormNotFound
    return link


def _issue_csrf_token(session: Session, link_id: UUID) -> str:
    now = utc_now()
    session.execute(
        delete(ParentFormCsrfToken).where(
            ParentFormCsrfToken.parent_form_link_id == link_id,
            ParentFormCsrfToken.expires_at <= now,
        )
    )
    token = secrets.token_urlsafe(32)
    session.add(
        ParentFormCsrfToken(
            parent_form_link_id=link_id,
            token_hash=_token_hash(token),
            expires_at=now + CSRF_TOKEN_LIFETIME,
        )
    )
    session.flush()
    return token
