from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    event,
    func,
    select,
)
from sqlalchemy.orm import Mapped, aliased, mapped_column
from sqlalchemy.orm import Session as DBSession

from periscool.db.models.base import Base
from periscool.db.models.students import name_key


class Activity(Base):
    __tablename__ = "activities"
    __table_args__ = (
        UniqueConstraint("year_id", "id", name="uq_activity_year_id"),
        UniqueConstraint("year_id", "name_key", name="uq_activity_year_name"),
        CheckConstraint("duration > 0", name="ck_activity_duration"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100))
    name_key: Mapped[str] = mapped_column(String(300))
    year_id: Mapped[int] = mapped_column(ForeignKey("scholar_years.id"))
    duration: Mapped[int] = mapped_column(Integer)  # in minutes


@event.listens_for(Activity, "before_insert")
@event.listens_for(Activity, "before_update")
def normalize_activity_name(mapper, connection, activity: Activity) -> None:
    activity.name = activity.name.strip()
    activity.name_key = name_key(activity.name)


class ScholarYear(Base):
    __tablename__ = "scholar_years"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class ScholarPeriod(Base):
    __tablename__ = "scholar_periods"
    __table_args__ = (CheckConstraint("id >= 1", name="ck_periods_positive_id"),)

    year_id: Mapped[int] = mapped_column(
        ForeignKey("scholar_years.id"), primary_key=True
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @classmethod
    def ids_are_contiguous(cls, session: DBSession) -> bool:
        invalid = (
            select(cls.year_id)
            .group_by(cls.year_id)
            .having((func.min(cls.id) != 1) | (func.max(cls.id) != func.count(cls.id)))
        )
        return not session.scalar(select(invalid.exists()))


class ScholarPeriodDate(Base):
    __tablename__ = "scholar_periods_dates"
    __table_args__ = (
        CheckConstraint(
            "end_date > start_date", name="ck_period_dates_end_after_start"
        ),
        ForeignKeyConstraint(
            ["year_id", "period_id"], ["scholar_periods.year_id", "scholar_periods.id"]
        ),
    )

    year_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    period_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)

    @classmethod
    def dates_are_ordered(cls, session: DBSession) -> bool:
        previous = aliased(cls)
        violations = (
            select(1)
            .select_from(cls)
            .join(
                previous,
                (previous.year_id == cls.year_id)
                & (previous.period_id < cls.period_id),
            )
            .where(cls.start_date < previous.end_date)
            .exists()
        )
        return not session.scalar(select(violations))


class ActivityAvailability(Base):
    # available activities for every scholar period and weekdays (depending on instructors'availability)
    __tablename__ = "activity_availability"
    __table_args__ = (
        ForeignKeyConstraint(
            ["year_id", "activity_id"],
            ["activities.year_id", "activities.id"],
            name="fk_activity_availability_year",
        ),
        CheckConstraint(
            "weekday IN (0, 1, 3, 4)", name="ck_activity_availability_weekday"
        ),
        ForeignKeyConstraint(
            ["year_id", "period_id"], ["scholar_periods.year_id", "scholar_periods.id"]
        ),
    )

    activity_id: Mapped[UUID] = mapped_column(
        ForeignKey("activities.id"), primary_key=True
    )
    year_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    period_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    weekday: Mapped[int] = mapped_column(
        Integer, primary_key=True
    )  # Python weekday convention: Monday=0, Tuesday=1, Thursday=3, Friday=4.
