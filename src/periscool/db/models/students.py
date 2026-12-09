from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column

from periscool.db.models.base import Base


class Student(Base):
    __tablename__ = "students"
    __table_args__ = (
        UniqueConstraint("first_name_key", "last_name_key", name="uq_student_names"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    first_name_key: Mapped[str] = mapped_column(String(300))
    last_name_key: Mapped[str] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


def name_key(value: str) -> str:
    return value.strip().casefold()


@event.listens_for(Student, "before_insert")
@event.listens_for(Student, "before_update")
def normalize_student_names(mapper, connection, student: Student) -> None:
    student.first_name = student.first_name.strip()
    student.last_name = student.last_name.strip()
    student.first_name_key = name_key(student.first_name)
    student.last_name_key = name_key(student.last_name)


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
