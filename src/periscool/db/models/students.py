from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from periscool.db.models.base import Base


class Student(Base):
    __tablename__ = "students"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))


class SchoolClass(Base):
    __tablename__ = "school_classes"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)


class StudentClass(Base):
    __tablename__ = "student_classes"

    # One current class per student.
    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    class_name: Mapped[str] = mapped_column(ForeignKey("school_classes.name"))


class CanteenAttendance(Base):
    __tablename__ = "canteen_attendance"
    __table_args__ = (
        CheckConstraint("weekday IN (0, 1, 3, 4)", name="ck_canteen_weekday"),
    )

    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    # Python weekday convention: Monday=0, Tuesday=1, Thursday=3, Friday=4.
    weekday: Mapped[int] = mapped_column(Integer, primary_key=True)
    attending: Mapped[bool] = mapped_column(Boolean)
