import csv
import io
from collections import defaultdict
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from periscool.db.models.activities import Activity
from periscool.db.models.student_answers import ActivityPreference, WeekdayAvailability
from periscool.db.models.students import Student, name_key
from periscool.services.admin_school import (
    lock_school,
    match_student,
    save_student,
    students_data,
)
from periscool.services.student_forms import (
    StudentFormValidationError,
    StudentFormYearInactive,
    load_admin_student_form,
    save_admin_student_form,
)

ImportKind = Literal["classes", "cantine", "classements", "derogations"]
HEADERS: dict[str, list[str]] = {
    "classes": ["prenom", "nom", "classe"],
    "cantine": ["prenom", "nom", "lundi", "mardi", "jeudi", "vendredi"],
    "classements": ["prenom", "nom", "activite", "rang"],
    "derogations": ["prenom", "nom", "periode", "jour", "disponibilite"],
}
DAYS = {"lundi": 0, "mardi": 1, "jeudi": 3, "vendredi": 4}
MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 10000


def safe_cell(value: str) -> str:
    if value.startswith(("'", "\t", "\r", "\n")) or value.lstrip().startswith(
        ("=", "+", "-", "@")
    ):
        return "'" + value
    return value


def unescape_cell(value: str) -> str:
    if value.startswith("'") and (
        value[1:].startswith("'")
        or value[1:].lstrip().startswith(("=", "+", "-", "@"))
        or value[1:].startswith(("\t", "\r", "\n"))
    ):
        return value[1:]
    return value


def write_csv(headers: list[str], rows: list[list]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(
        [
            [safe_cell(value) if isinstance(value, str) else value for value in row]
            for row in rows
        ]
    )
    return output.getvalue()


def parse_csv(kind: ImportKind, text: str) -> tuple[list[dict], list[str]]:
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise StudentFormValidationError("Le fichier dépasse 2 Mio.")
    text = text.removeprefix("\ufeff")
    first_line = text.splitlines()[0] if text else ""
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(
        io.StringIO(text, newline=""), delimiter=delimiter, strict=True
    )
    expected = HEADERS[kind]
    if (
        reader.fieldnames is None
        or len(reader.fieldnames) != len(set(reader.fieldnames))
        or set(reader.fieldnames) != set(expected)
    ):
        raise StudentFormValidationError(f"Colonnes attendues : {', '.join(expected)}.")
    deduplicated: dict[tuple, dict] = {}
    warnings = []
    try:
        for index, raw in enumerate(reader, start=2):
            if index > MAX_ROWS + 1:
                raise StudentFormValidationError("Le fichier dépasse 10 000 lignes.")
            if None in raw or any(value is None for value in raw.values()):
                raise StudentFormValidationError(
                    f"Ligne {index} : nombre de colonnes invalide."
                )
            row = {key: unescape_cell(value).strip() for key, value in raw.items()}
            if any(not row[key] or len(row[key]) > 100 for key in ("prenom", "nom")):
                raise StudentFormValidationError(
                    f"Ligne {index} : prénom et nom requis, 100 caractères maximum."
                )
            key: tuple = (name_key(row["prenom"]), name_key(row["nom"]))
            if kind == "classes" and len(row["classe"]) > 50:
                raise StudentFormValidationError(f"Ligne {index} : classe trop longue.")
            if kind == "cantine":
                for day in DAYS:
                    if row[day].casefold() not in ("oui", "non", "inconnu", ""):
                        raise StudentFormValidationError(
                            f"Ligne {index} : cantine : oui, non ou inconnu."
                        )
            if kind == "classements":
                if (
                    not row["activite"]
                    or not row["rang"].isdigit()
                    or int(row["rang"]) < 1
                    or int(row["rang"]) > MAX_ROWS
                ):
                    raise StudentFormValidationError(
                        f"Ligne {index} : activité et rang positif requis."
                    )
                key += (name_key(row["activite"]),)
            if kind == "derogations":
                if (
                    not row["periode"].isdigit()
                    or int(row["periode"]) < 1
                    or row["jour"].casefold() not in DAYS
                    or row["disponibilite"].casefold() not in ("oui", "non", "heritage")
                ):
                    raise StudentFormValidationError(
                        f"Ligne {index} : période/jour invalide ; disponibilité : oui, non ou heritage."
                    )
                row["jour"] = row["jour"].casefold()
                key += (int(row["periode"]), row["jour"])
            if key in deduplicated:
                warnings.append(
                    f"Ligne {deduplicated[key]['line']} remplacée par la ligne {index}."
                )
            row["line"] = str(index)
            deduplicated[key] = row
    except csv.Error as error:
        raise StudentFormValidationError(f"CSV invalide : {error}.")
    if not deduplicated:
        raise StudentFormValidationError("Le fichier ne contient aucune donnée.")
    return list(deduplicated.values()), warnings


def apply_import(session: Session, kind: ImportKind, year: int, text: str) -> dict:
    active_year = lock_school(session)
    if kind in ("classements", "derogations") and active_year != year:
        raise StudentFormYearInactive
    rows, warnings = parse_csv(kind, text)
    counts = {"crees": 0, "modifies": 0, "inchanges": 0}
    affected = []
    if kind in ("classes", "cantine"):
        for row in rows:
            student = match_student(session, row["prenom"], row["nom"])
            if student is None and kind != "classes":
                raise StudentFormValidationError(
                    f"Ligne {row['line']} : élève inconnu ; importez d’abord les élèves/classes."
                )
            old_version = student.version if student else None
            old_class = ""
            if student:
                from periscool.db.models.students import StudentClass

                student_class = session.get(StudentClass, student.id)
                old_class = student_class.class_name if student_class else ""
            student = save_student(
                session,
                student_id=student.id if student else None,
                first_name=row["prenom"]
                if kind == "classes" or student is None
                else student.first_name,
                last_name=row["nom"]
                if kind == "classes" or student is None
                else student.last_name,
                class_name=row["classe"] if kind == "classes" else old_class,
                canteen={
                    weekday: {"oui": True, "non": False, "inconnu": None, "": None}[
                        row[day].casefold()
                    ]
                    for day, weekday in DAYS.items()
                }
                if kind == "cantine"
                else None,
                expected_version=old_version,
            )
            action = (
                "crees"
                if old_version is None
                else "modifies"
                if student.version != old_version
                else "inchanges"
            )
            counts[action] += 1
            affected.append(f"{student.first_name} {student.last_name} : {action}")
    else:
        grouped: dict[UUID, list[dict]] = defaultdict(list)
        for row in rows:
            student = match_student(session, row["prenom"], row["nom"])
            if student is None:
                raise StudentFormValidationError(
                    f"Ligne {row['line']} : élève inconnu."
                )
            grouped[student.id].append(row)
        catalogue = {
            activity.name_key: activity.id
            for activity in session.scalars(
                select(Activity).where(Activity.year_id == year)
            )
        }
        for student_id, student_rows in grouped.items():
            form = load_admin_student_form(session, student_id, year)
            ranks = {
                choice.id: choice.rank
                for choice in form.activities
                if choice.rank is not None
            }
            availability: dict[tuple[int, int], bool | None] = {
                (info.period_id, info.weekday): info.override
                for info in form.availability_info
                if info.override is not None
            }
            before = (ranks.copy(), availability.copy())
            for row in student_rows:
                if kind == "classements":
                    activity_id = catalogue.get(name_key(row["activite"]))
                    if activity_id is None:
                        raise StudentFormValidationError(
                            f"Ligne {row['line']} : activité inconnue dans cette année."
                        )
                    ranks[activity_id] = int(row["rang"])
                else:
                    key = (int(row["periode"]), DAYS[row["jour"]])
                    if key not in {
                        (info.period_id, info.weekday)
                        for info in form.availability_info
                    }:
                        raise StudentFormValidationError(
                            f"Ligne {row['line']} : période non configurée."
                        )
                    value = {"oui": True, "non": False, "heritage": None}[
                        row["disponibilite"].casefold()
                    ]
                    if value is None:
                        availability.pop(key, None)
                    else:
                        availability[key] = value
            changed = before != (ranks, availability)
            if changed:
                save_admin_student_form(
                    session,
                    student_id=student_id,
                    year_id=year,
                    expected_version=form.version,
                    activity_ranks=ranks,
                    availability=availability,
                )
            action = "modifies" if changed else "inchanges"
            counts[action] += 1
            affected.append(f"{form.student_name} : {action}")
    return {"counts": counts, "warnings": warnings, "affected": affected}


def preview_import(session: Session, kind: ImportKind, year: int, text: str) -> dict:
    with session.begin_nested() as savepoint:
        result = apply_import(session, kind, year, text)
        savepoint.rollback()
    return result


def export_csv(session: Session, kind: ImportKind, year: int) -> str:
    from periscool.db.models.students import CanteenAttendance

    rows = []
    if kind == "classes":
        rows = [
            [row["prenom"], row["nom"], row["classe"]] for row in students_data(session)
        ]
    elif kind == "cantine":
        for student in session.scalars(
            select(Student).order_by(Student.last_name_key, Student.first_name_key)
        ):
            baseline = {
                row.weekday: row.attending
                for row in session.scalars(
                    select(CanteenAttendance).where(
                        CanteenAttendance.student_id == student.id
                    )
                )
            }
            rows.append(
                [
                    student.first_name,
                    student.last_name,
                    *[
                        "inconnu"
                        if day not in baseline
                        else "oui"
                        if baseline[day]
                        else "non"
                        for day in DAYS.values()
                    ],
                ]
            )
    elif kind == "classements":
        rows = [
            list(row)
            for row in session.execute(
                select(
                    Student.first_name,
                    Student.last_name,
                    Activity.name,
                    ActivityPreference.rank,
                )
                .join(ActivityPreference, ActivityPreference.student_id == Student.id)
                .join(Activity, Activity.id == ActivityPreference.activity_id)
                .where(ActivityPreference.year_id == year)
                .order_by(
                    Student.last_name_key,
                    Student.first_name_key,
                    ActivityPreference.rank,
                )
            )
        ]
    else:
        day_names = {value: key for key, value in DAYS.items()}
        rows = [
            [first, last, period, day_names[day], "oui" if value else "non"]
            for first, last, period, day, value in session.execute(
                select(
                    Student.first_name,
                    Student.last_name,
                    WeekdayAvailability.scholar_period_id,
                    WeekdayAvailability.weekday,
                    WeekdayAvailability.available,
                )
                .join(WeekdayAvailability, WeekdayAvailability.student_id == Student.id)
                .where(WeekdayAvailability.year_id == year)
                .order_by(
                    Student.last_name_key,
                    Student.first_name_key,
                    WeekdayAvailability.scholar_period_id,
                    WeekdayAvailability.weekday,
                )
            )
        ]
    return write_csv(HEADERS[kind], rows)
