from periscool.db.models.base import Base

from uuid import UUID, uuid4
from datetime import date

from sqlalchemy import String, Uuid, Integer, Date, CheckConstraint, func, select, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, Session as DBSession, aliased


class Activity(Base):
    __tablename__ = "activities"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100))


class ScholarPeriod(Base):
    __tablename__ = "scholar_periods"
    __table_args__ = (
        CheckConstraint("id >= 1", name="ck_periods_positive_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @classmethod
    def ids_are_contiguous(cls, session: DBSession) -> bool:
        count, minimum, maximum = session.execute(
            select(func.count(cls.id), func.min(cls.id), func.max(cls.id))
        ).one()
        return count == 0 or (minimum == 1 and maximum == count)


class ScholarPeriodDate(Base):
    __tablename__ = "scholar_periods_dates"
    __table_args__ = (CheckConstraint("end_date > start_date", name="ck_period_dates_end_after_start"),)

    id: Mapped[int] = mapped_column(ForeignKey("scholar_periods.id"), primary_key=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)

    @classmethod
    def dates_are_ordered(cls, session: DBSession) -> bool:
        previous = aliased(cls)
        violations = (
            select(1)
            .select_from(cls)
            .join(previous, previous.id < cls.id)
            .where(cls.start_date < previous.end_date)
            .exists()
        )
        return not session.scalar(select(violations))


class ActivityAvailability(Base):
    # available activities for every scholar period and weekdays (depending on instructors'availability)
    __tablename__ = "activity_availability"
    __table_args__ = (
        CheckConstraint("weekday IN (0, 1, 3, 4)", name="ck_canteen_weekday"),
    )

    activity_id: Mapped[UUID] = mapped_column(ForeignKey("activities.id"), primary_key=True)
    period_id: Mapped[int] = mapped_column(ForeignKey("scholar_periods.id"), primary_key=True)
    weekday: Mapped[int] = mapped_column(Integer, primary_key=True)  # Python weekday convention: Monday=0, Tuesday=1, Thursday=3, Friday=4.