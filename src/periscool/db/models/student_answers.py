from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from periscool.db.models.base import Base


class ActivityPreference(Base):
    __tablename__ = "activity_preferences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["year_id", "activity_id"],
            ["activities.year_id", "activities.id"],
            name="fk_activity_preference_year",
        ),
        UniqueConstraint(
            "student_id", "year_id", "rank", name="uq_student_activity_rank"
        ),
        CheckConstraint("rank > 0", name="ck_activity_rank_positive"),
    )

    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    year_id: Mapped[int] = mapped_column(
        ForeignKey("scholar_years.id"), primary_key=True
    )
    activity_id: Mapped[UUID] = mapped_column(
        ForeignKey("activities.id"), primary_key=True
    )
    rank: Mapped[int] = mapped_column(Integer)

    @classmethod
    def ranks_are_contiguous(cls, session: Session) -> bool:
        """Check that each student's yearly ranks start at 1 without gaps."""
        invalid = (
            select(cls.student_id)
            .group_by(cls.student_id, cls.year_id)
            .having(
                (func.min(cls.rank) != 1)
                | (func.max(cls.rank) != func.count(func.distinct(cls.rank)))
            )
        )
        return not session.scalar(select(invalid.exists()))


class ScholarPeriodMaxActivities(Base):
    __tablename__ = "scholar_periods_availabilities"
    __table_args__ = (
        CheckConstraint("max_activities >= 0", name="ck_max_activities_non_negative"),
        ForeignKeyConstraint(
            ["year_id", "scholar_period_id"],
            ["scholar_periods.year_id", "scholar_periods.id"],
        ),
    )

    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    year_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scholar_period_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    max_activities: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1")
    )


class WeekdayAvailability(Base):
    __tablename__ = "availability_overrides"
    __table_args__ = (
        CheckConstraint("weekday IN (0, 1, 3, 4)", name="ck_override_weekday"),
        ForeignKeyConstraint(
            ["year_id", "scholar_period_id"],
            ["scholar_periods.year_id", "scholar_periods.id"],
        ),
    )

    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    year_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scholar_period_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    weekday: Mapped[int] = mapped_column(Integer, primary_key=True)
    available: Mapped[bool] = mapped_column(Boolean)
