import hashlib
import json
from dataclasses import asdict
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Table, delete, select, update
from sqlalchemy.orm import Session

from periscool.db.models.activities import (
    Activity,
    ActivityAvailability,
    ScholarPeriod,
    ScholarPeriodDate,
    ScholarYear,
)
from periscool.db.models.school import SchoolClass, SchoolSettings
from periscool.db.models.student_answers import (
    ActivityPreference,
    ScholarPeriodMaxActivities,
    WeekdayAvailability,
)
from periscool.db.models.student_forms import (
    StudentFormCsrfToken,
    StudentFormLink,
    StudentFormRevision,
    StudentFormSettings,
)
from periscool.db.models.students import (
    CanteenAttendance,
    Student,
    StudentClass,
    name_key,
)
from periscool.services.school_settings import (
    get_active_school_year,
    set_active_school_year,
)
from periscool.services.student_forms import (
    StudentFormStaleSubmission,
    StudentFormValidationError,
    load_admin_student_form,
)


def lock_school(session: Session) -> int | None:
    return get_active_school_year(session, for_update=True)


def json_value(value):
    if isinstance(value, (UUID, date, datetime)):
        return str(value)
    raise TypeError(f"Unsupported value: {type(value).__name__}")


def snapshot(session: Session) -> str:
    models = (
        Student,
        StudentClass,
        CanteenAttendance,
        ScholarYear,
        ScholarPeriod,
        ScholarPeriodDate,
        Activity,
        ActivityAvailability,
        SchoolSettings,
        StudentFormSettings,
        ActivityPreference,
        WeekdayAvailability,
        ScholarPeriodMaxActivities,
        StudentFormRevision,
        StudentFormLink,
    )
    data = []
    for model in models:
        table = model.__table__
        assert isinstance(table, Table)
        rows = [
            list(row)
            for row in session.execute(
                select(table).order_by(*table.primary_key.columns)
            )
        ]
        data.append([table.name, rows])
    return hashlib.sha256(
        json.dumps(data, default=json_value, ensure_ascii=False).encode()
    ).hexdigest()


def students_data(session: Session) -> list[dict]:
    return [
        {
            "id": str(student.id),
            "prenom": student.first_name,
            "nom": student.last_name,
            "classe": class_name or "",
            "version": student.version,
        }
        for student, class_name in session.execute(
            select(Student, StudentClass.class_name)
            .outerjoin(StudentClass, StudentClass.student_id == Student.id)
            .order_by(Student.last_name_key, Student.first_name_key)
        )
    ]


def configuration(session: Session) -> dict:
    return {
        "active_year": get_active_school_year(session),
        "years": list(
            session.scalars(select(ScholarYear.id).order_by(ScholarYear.id.desc()))
        ),
        "classes": list(
            session.scalars(select(SchoolClass.name).order_by(SchoolClass.name))
        ),
    }


def year_data(session: Session, year: int) -> dict:
    school_year = session.get(ScholarYear, year)
    if school_year is None:
        raise StudentFormValidationError("Année scolaire introuvable.")
    settings = session.get(StudentFormSettings, year)
    periods = []
    for period in session.scalars(
        select(ScholarPeriod)
        .where(ScholarPeriod.year_id == year)
        .order_by(ScholarPeriod.id)
    ):
        dates = session.get(ScholarPeriodDate, (year, period.id))
        periods.append(
            {
                "id": period.id,
                "debut": str(dates.start_date) if dates else "",
                "fin": str(dates.end_date) if dates else "",
            }
        )
    return {
        "year": year,
        "version": school_year.version,
        "editing_enabled": bool(settings and settings.form_editing_enabled),
        "configurable": can_configure_year(session, year),
        "periods": periods,
        "activities": [
            {"id": str(activity.id), "nom": activity.name, "duree": activity.duration}
            for activity in session.scalars(
                select(Activity)
                .where(Activity.year_id == year)
                .order_by(Activity.name_key)
            )
        ],
    }


def can_configure_year(session: Session, year: int) -> bool:
    if get_active_school_year(session) == year:
        return True
    return not any(
        session.scalar(select(model.student_id).where(model.year_id == year).limit(1))
        is not None
        for model in (
            ActivityPreference,
            WeekdayAvailability,
            ScholarPeriodMaxActivities,
            StudentFormRevision,
            StudentFormLink,
        )
    )


def require_configurable(session: Session, year: int) -> None:
    if session.get(ScholarYear, year) is None or not can_configure_year(session, year):
        raise StudentFormValidationError("Cette année est en consultation uniquement.")


def student_detail(session: Session, student_id: UUID, year: int) -> dict:
    form = load_admin_student_form(session, student_id, year)
    student = session.get(Student, student_id)
    assert student is not None
    student_class = session.get(StudentClass, student_id)
    return {
        **asdict(form),
        "id": str(student_id),
        "prenom": student.first_name,
        "nom": student.last_name,
        "classe": student_class.class_name if student_class else "",
        "student_version": student.version,
        "canteen": {
            row.weekday: row.attending
            for row in session.scalars(
                select(CanteenAttendance).where(
                    CanteenAttendance.student_id == student_id
                )
            )
        },
    }


def match_student(session: Session, first_name: str, last_name: str) -> Student | None:
    return session.scalar(
        select(Student).where(
            Student.first_name_key == name_key(first_name),
            Student.last_name_key == name_key(last_name),
        )
    )


def save_student(
    session: Session,
    *,
    student_id: UUID | None,
    first_name: str,
    last_name: str,
    class_name: str,
    canteen: dict[int, bool | None] | None = None,
    expected_version: int | None = None,
) -> Student:
    lock_school(session)
    first_name, last_name, class_name = (
        first_name.strip(),
        last_name.strip(),
        class_name.strip(),
    )
    if (
        not first_name
        or not last_name
        or len(first_name) > 100
        or len(last_name) > 100
        or len(class_name) > 50
    ):
        raise StudentFormValidationError(
            "Prénom et nom requis (100 caractères maximum) ; classe : 50 caractères maximum."
        )
    existing = match_student(session, first_name, last_name)
    if existing and existing.id != student_id:
        raise StudentFormValidationError(
            "Un élève possède déjà ce prénom et ce nom. Distinguez les homonymes."
        )
    student = session.get(Student, student_id) if student_id else None
    if student_id and student is None:
        raise StudentFormValidationError("Élève introuvable.")
    if student is not None and expected_version != student.version:
        raise StudentFormStaleSubmission(
            "Les données scolaires ont changé. Rechargez l’élève."
        )
    if student is None:
        student = Student(first_name=first_name, last_name=last_name)
        session.add(student)
        session.flush()
    changed = student.first_name != first_name or student.last_name != last_name
    student.first_name, student.last_name = first_name, last_name
    student_class = session.get(StudentClass, student.id)
    changed |= (student_class.class_name if student_class else "") != class_name
    if class_name:
        if session.get(SchoolClass, class_name) is None:
            session.add(SchoolClass(name=class_name))
            session.flush()
        if student_class:
            student_class.class_name = class_name
        else:
            session.add(StudentClass(student_id=student.id, class_name=class_name))
    elif student_class:
        session.delete(student_class)
    baseline_changed = False
    for weekday, value in (canteen or {}).items():
        if weekday not in (0, 1, 3, 4) or (
            value is not None and type(value) is not bool
        ):
            raise StudentFormValidationError("Présence cantine invalide.")
        row = session.get(CanteenAttendance, (student.id, weekday))
        if (row.attending if row else None) == value:
            continue
        baseline_changed = True
        if value is None:
            if row:
                session.delete(row)
        elif row:
            row.attending = value
        else:
            session.add(
                CanteenAttendance(
                    student_id=student.id, weekday=weekday, attending=value
                )
            )
    if changed or baseline_changed:
        student.version += 1
        session.execute(
            update(StudentFormRevision)
            .where(StudentFormRevision.student_id == student.id)
            .values(
                version=StudentFormRevision.version + 1,
            )
        )
    session.flush()
    return student


def delete_impact(session: Session, ids: list[UUID]) -> dict[str, int]:
    if not ids or len(ids) != len(set(ids)):
        raise StudentFormValidationError("Sélectionnez des élèves distincts.")
    if len(list(session.scalars(select(Student.id).where(Student.id.in_(ids))))) != len(
        ids
    ):
        raise StudentFormStaleSubmission("La sélection d’élèves a changé.")
    result = {"eleves": len(ids)}
    for label, model in (
        ("classements", ActivityPreference),
        ("derogations", WeekdayAvailability),
        ("liens", StudentFormLink),
        ("presences_cantine", CanteenAttendance),
        ("limites_activites", ScholarPeriodMaxActivities),
    ):
        result[label] = len(
            list(
                session.scalars(
                    select(model.student_id).where(model.student_id.in_(ids))
                )
            )
        )
    return result


def delete_students(session: Session, ids: list[UUID]) -> None:
    delete_impact(session, ids)
    links = select(StudentFormLink.id).where(StudentFormLink.student_id.in_(ids))
    session.execute(
        delete(StudentFormCsrfToken).where(
            StudentFormCsrfToken.student_form_link_id.in_(links)
        )
    )
    for model in (
        StudentFormLink,
        StudentFormRevision,
        ActivityPreference,
        WeekdayAvailability,
        ScholarPeriodMaxActivities,
        CanteenAttendance,
        StudentClass,
    ):
        session.execute(delete(model).where(model.student_id.in_(ids)))
    session.execute(delete(Student).where(Student.id.in_(ids)))


def create_year(session: Session, year: int) -> None:
    lock_school(session)
    if year < 1900 or year > 9999 or session.get(ScholarYear, year) is not None:
        raise StudentFormValidationError(
            "Choisissez une nouvelle année entre 1900 et 9999."
        )
    session.add(ScholarYear(id=year))
    session.flush()


def configure_year(
    session: Session,
    year: int,
    periods: list[dict],
    activities: list[dict],
    expected_version: int,
) -> None:
    lock_school(session)
    require_configurable(session, year)
    school_year = session.get(ScholarYear, year)
    assert school_year is not None
    if school_year.version != expected_version:
        raise StudentFormStaleSubmission(
            "La configuration a changé. Rechargez l’année."
        )
    if [row["id"] for row in periods] != list(range(1, len(periods) + 1)):
        raise StudentFormValidationError(
            "Les périodes doivent se suivre à partir de 1."
        )
    dates: list[tuple[date, date]] = []
    for row in periods:
        if bool(row.get("debut")) != bool(row.get("fin")):
            raise StudentFormValidationError(
                "Fournissez les deux dates de chaque période, ou aucune."
            )
        if row.get("debut"):
            try:
                start, end = (
                    date.fromisoformat(row["debut"]),
                    date.fromisoformat(row["fin"]),
                )
            except ValueError:
                raise StudentFormValidationError("Date invalide ; utilisez AAAA-MM-JJ.")
            if end <= start or (dates and start < dates[-1][1]):
                raise StudentFormValidationError(
                    "Les dates des périodes doivent être ordonnées et non superposées."
                )
            dates.append((start, end))
    names = [name_key(row["nom"]) for row in activities]
    if len(names) != len(set(names)) or any(not key for key in names):
        raise StudentFormValidationError(
            "Les noms d’activités doivent être distincts et non vides."
        )
    current_periods = set(
        session.scalars(select(ScholarPeriod.id).where(ScholarPeriod.year_id == year))
    )
    removed_periods = current_periods - {row["id"] for row in periods}
    for model, column in (
        (WeekdayAvailability, WeekdayAvailability.scholar_period_id),
        (ScholarPeriodMaxActivities, ScholarPeriodMaxActivities.scholar_period_id),
        (ActivityAvailability, ActivityAvailability.period_id),
    ):
        if (
            session.scalar(
                select(column)
                .where(model.year_id == year, column.in_(removed_periods))
                .limit(1)
            )
            is not None
        ):
            raise StudentFormValidationError(
                "Une période supprimée est encore utilisée."
            )
    current_activities = {
        str(row.id): row
        for row in session.scalars(select(Activity).where(Activity.year_id == year))
    }
    supplied_ids = [row["id"] for row in activities if row.get("id")]
    if (
        len(supplied_ids) != len(set(supplied_ids))
        or set(supplied_ids) - current_activities.keys()
    ):
        raise StudentFormValidationError("Identifiant d’activité inconnu ou répété.")
    removed = [
        row.id for key, row in current_activities.items() if key not in supplied_ids
    ]
    for activity_model in (ActivityPreference, ActivityAvailability):
        if (
            session.scalar(
                select(activity_model.activity_id)
                .where(activity_model.activity_id.in_(removed))
                .limit(1)
            )
            is not None
        ):
            raise StudentFormValidationError(
                "Une activité supprimée est encore utilisée."
            )
    session.execute(delete(ScholarPeriodDate).where(ScholarPeriodDate.year_id == year))
    session.execute(
        delete(ScholarPeriod).where(
            ScholarPeriod.year_id == year, ScholarPeriod.id.in_(removed_periods)
        )
    )
    for row in periods:
        if row["id"] not in current_periods:
            session.add(ScholarPeriod(year_id=year, id=row["id"]))
    session.flush()
    school_year.version += 1
    for row in periods:
        if row.get("debut"):
            session.add(
                ScholarPeriodDate(
                    year_id=year,
                    period_id=row["id"],
                    start_date=date.fromisoformat(row["debut"]),
                    end_date=date.fromisoformat(row["fin"]),
                )
            )
    session.execute(delete(Activity).where(Activity.id.in_(removed)))
    for row in activities:
        if not row["nom"].strip() or len(row["nom"].strip()) > 100 or row["duree"] <= 0:
            raise StudentFormValidationError(
                "Activité : nom requis (100 caractères maximum), durée positive."
            )
        activity = current_activities.get(row.get("id", ""))
        if activity:
            activity.name, activity.duration = row["nom"], row["duree"]
        else:
            session.add(Activity(year_id=year, name=row["nom"], duration=row["duree"]))
    session.execute(
        update(StudentFormRevision)
        .where(StudentFormRevision.year_id == year)
        .values(version=StudentFormRevision.version + 1)
    )
    session.flush()


def activate_year(session: Session, year: int) -> None:
    lock_school(session)
    set_active_school_year(session, year)
