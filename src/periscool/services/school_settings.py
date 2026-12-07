from sqlalchemy import select
from sqlalchemy.orm import Session

from periscool.db.models.activities import ScholarYear
from periscool.db.models.school import SchoolSettings


class SchoolYearValidationError(ValueError):
    pass


def get_active_school_year(session: Session, *, for_update: bool = False) -> int | None:
    if for_update:
        settings = session.scalar(
            select(SchoolSettings)
            .where(SchoolSettings.id == 1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    else:
        settings = session.get(SchoolSettings, 1)
    return settings.active_year_id if settings is not None else None


def set_active_school_year(session: Session, year_id: int | None) -> None:
    if year_id is not None and session.get(ScholarYear, year_id) is None:
        raise SchoolYearValidationError("Choisissez une année scolaire configurée.")

    settings = session.scalar(
        select(SchoolSettings)
        .where(SchoolSettings.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if settings is None:
        session.add(SchoolSettings(id=1, active_year_id=year_id))
    else:
        settings.active_year_id = year_id
    session.flush()
