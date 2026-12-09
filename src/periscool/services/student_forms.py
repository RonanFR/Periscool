import hashlib
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TypeAlias
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from periscool.db.models.activities import (
    Activity,
    ScholarPeriod,
    ScholarPeriodDate,
    ScholarYear,
)
from periscool.db.models.student_answers import ActivityPreference, WeekdayAvailability
from periscool.db.models.student_forms import (
    StudentFormCsrfToken,
    StudentFormLink,
    StudentFormRevision,
    StudentFormSettings,
    utc_now,
)
from periscool.db.models.students import CanteenAttendance, Student
from periscool.services.school_settings import get_active_school_year

AvailabilityValue: TypeAlias = bool | None
WEEKDAYS = ((0, "lundi"), (1, "mardi"), (3, "jeudi"), (4, "vendredi"))
CSRF_TOKEN_LIFETIME = timedelta(hours=2)


class StudentFormNotFound(Exception):
    pass


class StudentFormYearInactive(Exception):
    pass


class StudentFormEditingDisabled(Exception):
    pass


class StudentFormStaleSubmission(Exception):
    pass


class StudentFormValidationError(Exception):
    pass


@dataclass(frozen=True)
class ActivityChoice:
    id: UUID
    name: str
    rank: int | None


@dataclass(frozen=True)
class PeriodDetails:
    id: int
    start_date: date | None
    end_date: date | None


@dataclass(frozen=True)
class AvailabilityInfo:
    period_id: int
    weekday: int
    weekday_name: str
    override: AvailabilityValue
    school_baseline: AvailabilityValue

    @property
    def default_available(self) -> bool:
        return self.school_baseline if self.school_baseline is not None else True

    @property
    def available(self) -> bool:
        return self.override if self.override is not None else self.default_available

    @property
    def baseline_label(self) -> str:
        if self.school_baseline is None:
            return "Disponibilité présumée (à confirmer)"
        return (
            "Disponible (présence cantine)"
            if self.school_baseline
            else "Indisponible (absence cantine)"
        )


@dataclass(frozen=True)
class StudentFormData:
    student_name: str
    year_id: int
    version: int
    activities: list[ActivityChoice]
    periods: list[PeriodDetails]
    availability_info: list[AvailabilityInfo]
    editing_enabled: bool
    csrf_token: str | None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_student_form_link(session: Session, student_id: UUID) -> str:
    """Create the child's link for the active year and return its raw token once."""
    year_id = _active_year_for_link_management(session)
    if session.get(Student, student_id) is None:
        raise StudentFormNotFound
    now = utc_now()
    session.execute(
        update(StudentFormLink)
        .where(
            StudentFormLink.student_id == student_id,
            StudentFormLink.year_id == year_id,
            StudentFormLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    token = secrets.token_urlsafe(32)
    session.add(
        StudentFormLink(
            student_id=student_id,
            year_id=year_id,
            token_hash=_token_hash(token),
            created_at=now,
        )
    )
    session.flush()
    return token


def revoke_student_form_link(session: Session, student_id: UUID) -> int:
    year_id = _active_year_for_link_management(session)
    result = session.execute(
        update(StudentFormLink)
        .where(
            StudentFormLink.student_id == student_id,
            StudentFormLink.year_id == year_id,
            StudentFormLink.revoked_at.is_(None),
        )
        .values(revoked_at=utc_now())
    )
    return result.rowcount or 0


def _lock_form_settings(session: Session, year_id: int) -> StudentFormSettings | None:
    return session.scalar(
        select(StudentFormSettings)
        .where(StudentFormSettings.year_id == year_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _active_year_for_link_management(session: Session) -> int:
    year_id = get_active_school_year(session, for_update=True)
    if year_id is None:
        raise StudentFormYearInactive
    return year_id


def set_form_editing_enabled(session: Session, enabled: bool) -> None:
    year_id = _active_year_for_link_management(session)
    settings = _lock_form_settings(session, year_id)
    if settings is None:
        session.add(StudentFormSettings(year_id=year_id, form_editing_enabled=enabled))
    else:
        settings.form_editing_enabled = enabled
    session.flush()


def load_student_form(session: Session, token: str) -> StudentFormData:
    active_year = get_active_school_year(session, for_update=True)
    link = _active_link(session, token)
    year_id = link.year_id
    if active_year != year_id:
        raise StudentFormYearInactive
    return _load_answers(session, link.student_id, year_id, link.id)


def load_admin_student_form(
    session: Session, student_id: UUID, year_id: int
) -> StudentFormData:
    get_active_school_year(session, for_update=True)
    return _load_answers(session, student_id, year_id)


def _load_answers(
    session: Session,
    student_id: UUID,
    year_id: int,
    link_id: UUID | None = None,
) -> StudentFormData:
    student = session.scalar(
        select(Student).where(Student.id == student_id).with_for_update()
    )
    if student is None:
        raise StudentFormNotFound

    if session.get(ScholarYear, year_id) is None:
        raise StudentFormYearInactive

    settings = session.get(StudentFormSettings, year_id)
    editing_enabled = bool(settings and settings.form_editing_enabled)
    csrf_token: str | None = None
    revision = session.get(StudentFormRevision, (student_id, year_id))
    if revision is None:
        revision = StudentFormRevision(
            student_id=student_id, year_id=year_id, version=0
        )
        session.add(revision)
        session.flush()

    activities: list[ActivityChoice] = []
    periods: list[PeriodDetails] = []
    availability_info: list[AvailabilityInfo] = []

    ranks = {
        preference.activity_id: preference.rank
        for preference in session.scalars(
            select(ActivityPreference).where(
                ActivityPreference.student_id == student_id,
                ActivityPreference.year_id == year_id,
            )
        )
    }
    activities = [
        ActivityChoice(activity.id, activity.name, ranks.get(activity.id))
        for activity in session.scalars(
            select(Activity)
            .where(Activity.year_id == year_id)
            .order_by(Activity.name, Activity.id)
        )
    ]

    periods = [
        PeriodDetails(period_id, start_date, end_date)
        for period_id, start_date, end_date in session.execute(
            select(
                ScholarPeriod.id,
                ScholarPeriodDate.start_date,
                ScholarPeriodDate.end_date,
            )
            .outerjoin(
                ScholarPeriodDate,
                (ScholarPeriodDate.year_id == ScholarPeriod.year_id)
                & (ScholarPeriodDate.period_id == ScholarPeriod.id),
            )
            .where(ScholarPeriod.year_id == year_id)
            .order_by(ScholarPeriod.id)
        )
    ]
    overrides = {
        (row.scholar_period_id, row.weekday): row.available
        for row in session.scalars(
            select(WeekdayAvailability).where(
                WeekdayAvailability.student_id == student_id,
                WeekdayAvailability.year_id == year_id,
            )
        )
    }
    baselines = {
        row.weekday: row.attending
        for row in session.scalars(
            select(CanteenAttendance).where(CanteenAttendance.student_id == student_id)
        )
    }
    availability_info = [
        AvailabilityInfo(
            period_id=period.id,
            weekday=weekday,
            weekday_name=weekday_name,
            override=overrides.get((period.id, weekday)),
            school_baseline=baselines.get(weekday),
        )
        for period in periods
        for weekday, weekday_name in WEEKDAYS
    ]

    if editing_enabled and link_id is not None:
        csrf_token = _issue_csrf_token(session, link_id)

    return StudentFormData(
        student_name=f"{student.first_name} {student.last_name}",
        year_id=year_id,
        version=revision.version,
        activities=activities,
        periods=periods,
        availability_info=availability_info,
        editing_enabled=editing_enabled,
        csrf_token=csrf_token,
    )


def save_student_form(
    session: Session,
    *,
    token: str,
    csrf_token: str,
    expected_version: int,
    activity_ranks: dict[UUID, int],
    availability: dict[tuple[int, int], AvailabilityValue],
) -> int:
    active_year = get_active_school_year(session, for_update=True)
    link = _active_link(session, token)
    year_id = link.year_id
    if active_year != year_id:
        raise StudentFormYearInactive
    settings = _lock_form_settings(session, year_id)
    if settings is None or not settings.form_editing_enabled:
        raise StudentFormEditingDisabled
    if session.get(ScholarYear, year_id) is None:
        raise StudentFormYearInactive

    csrf_row = session.scalar(
        select(StudentFormCsrfToken).where(
            StudentFormCsrfToken.student_form_link_id == link.id,
            StudentFormCsrfToken.token_hash == _token_hash(csrf_token),
            StudentFormCsrfToken.expires_at > utc_now(),
        )
    )
    if csrf_row is None:
        raise StudentFormValidationError(
            "Le formulaire a expiré. Rechargez-le avant d’enregistrer vos réponses."
        )
    session.delete(csrf_row)
    return _save_answers(
        session,
        link.student_id,
        year_id,
        expected_version,
        activity_ranks,
        availability,
    )


def save_admin_student_form(
    session: Session,
    *,
    student_id: UUID,
    year_id: int,
    expected_version: int,
    activity_ranks: dict[UUID, int],
    availability: dict[tuple[int, int], AvailabilityValue],
) -> int:
    if get_active_school_year(session, for_update=True) != year_id:
        raise StudentFormYearInactive
    return _save_answers(
        session, student_id, year_id, expected_version, activity_ranks, availability
    )


def _save_answers(
    session: Session,
    student_id: UUID,
    year_id: int,
    expected_version: int,
    activity_ranks: dict[UUID, int],
    availability: dict[tuple[int, int], AvailabilityValue],
) -> int:
    if session.get(Student, student_id) is None:
        raise StudentFormNotFound
    if expected_version < 0:
        raise StudentFormValidationError("La version du formulaire est invalide.")
    activity_ids = set(
        session.scalars(select(Activity.id).where(Activity.year_id == year_id))
    )
    if set(activity_ranks) - activity_ids:
        raise StudentFormValidationError(
            "Une ou plusieurs activités sélectionnées ne sont pas disponibles."
        )
    ranks = list(activity_ranks.values())
    if any(rank < 1 for rank in ranks) or sorted(ranks) != list(
        range(1, len(ranks) + 1)
    ):
        raise StudentFormValidationError(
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
            raise StudentFormValidationError("Un choix de disponibilité est invalide.")

    revision = session.get(StudentFormRevision, (student_id, year_id))
    if revision is None or revision.version != expected_version:
        raise StudentFormStaleSubmission(
            "Le formulaire a été modifié depuis son ouverture. Rechargez-le avant d’enregistrer vos réponses."
        )

    result = session.execute(
        update(StudentFormRevision)
        .where(
            StudentFormRevision.student_id == student_id,
            StudentFormRevision.year_id == year_id,
            StudentFormRevision.version == expected_version,
        )
        .values(version=expected_version + 1)
    )
    if result.rowcount != 1:
        raise StudentFormStaleSubmission(
            "Le formulaire a été modifié depuis son ouverture. Rechargez-le avant d’enregistrer vos réponses."
        )

    session.execute(
        delete(ActivityPreference).where(
            ActivityPreference.student_id == student_id,
            ActivityPreference.year_id == year_id,
        )
    )
    session.execute(
        delete(WeekdayAvailability).where(
            WeekdayAvailability.student_id == student_id,
            WeekdayAvailability.year_id == year_id,
        )
    )
    session.add_all(
        ActivityPreference(
            student_id=student_id,
            year_id=year_id,
            activity_id=activity_id,
            rank=rank,
        )
        for activity_id, rank in activity_ranks.items()
    )
    session.add_all(
        WeekdayAvailability(
            student_id=student_id,
            year_id=year_id,
            scholar_period_id=period_id,
            weekday=weekday,
            available=available,
        )
        for (period_id, weekday), available in availability.items()
        if available is not None
    )

    new_version = expected_version + 1
    session.flush()
    return new_version


def _active_link(session: Session, token: str) -> StudentFormLink:
    link = session.scalar(
        select(StudentFormLink).where(
            StudentFormLink.token_hash == _token_hash(token),
            StudentFormLink.revoked_at.is_(None),
        )
    )
    if link is None:
        raise StudentFormNotFound
    return link


def _issue_csrf_token(session: Session, link_id: UUID) -> str:
    now = utc_now()
    session.execute(
        delete(StudentFormCsrfToken).where(
            StudentFormCsrfToken.student_form_link_id == link_id,
            StudentFormCsrfToken.expires_at <= now,
        )
    )
    token = secrets.token_urlsafe(32)
    session.add(
        StudentFormCsrfToken(
            student_form_link_id=link_id,
            token_hash=_token_hash(token),
            expires_at=now + CSRF_TOKEN_LIFETIME,
        )
    )
    session.flush()
    return token
