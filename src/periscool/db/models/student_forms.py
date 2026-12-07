from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from periscool.db.models.base import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


class StudentFormLink(Base):
    __tablename__ = "student_form_links"
    __table_args__ = (
        Index(
            "uq_student_form_links_active_student_year",
            "student_id",
            "year_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            sqlite_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    student_id: Mapped[UUID] = mapped_column(ForeignKey("students.id"), index=True)
    year_id: Mapped[int] = mapped_column(ForeignKey("scholar_years.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StudentFormSettings(Base):
    __tablename__ = "student_form_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_student_form_settings_singleton"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    form_editing_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class StudentFormRevision(Base):
    __tablename__ = "student_form_revisions"
    __table_args__ = (
        CheckConstraint("version >= 0", name="ck_student_form_revision_non_negative"),
    )

    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    year_id: Mapped[int] = mapped_column(
        ForeignKey("scholar_years.id"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class StudentFormCsrfToken(Base):
    __tablename__ = "student_form_csrf_tokens"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    student_form_link_id: Mapped[UUID] = mapped_column(
        ForeignKey("student_form_links.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
