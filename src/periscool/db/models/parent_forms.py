from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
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


class ParentFormLink(Base):
    __tablename__ = "parent_form_links"
    __table_args__ = (
        Index(
            "uq_parent_form_links_active_student",
            "student_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            sqlite_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    student_id: Mapped[UUID] = mapped_column(ForeignKey("students.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ParentFormSettings(Base):
    __tablename__ = "parent_form_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_parent_form_settings_singleton"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    active_year_id: Mapped[int | None] = mapped_column(
        ForeignKey("scholar_years.id", name="fk_parent_form_settings_active_year")
    )
    parent_editing_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class ParentFormRevision(Base):
    __tablename__ = "parent_form_revisions"
    __table_args__ = (
        CheckConstraint("version >= 0", name="ck_parent_form_revision_non_negative"),
    )

    student_id: Mapped[UUID] = mapped_column(
        ForeignKey("students.id"), primary_key=True
    )
    year_id: Mapped[int] = mapped_column(
        ForeignKey("scholar_years.id"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ParentFormCsrfToken(Base):
    __tablename__ = "parent_form_csrf_tokens"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    parent_form_link_id: Mapped[UUID] = mapped_column(
        ForeignKey("parent_form_links.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ParentFormSubmission(Base):
    __tablename__ = "parent_form_submissions"
    __table_args__ = (
        CheckConstraint(
            "revision > 0", name="ck_parent_form_submission_revision_positive"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    parent_form_link_id: Mapped[UUID] = mapped_column(
        ForeignKey("parent_form_links.id")
    )
    year_id: Mapped[int] = mapped_column(ForeignKey("scholar_years.id"))
    revision: Mapped[int] = mapped_column(Integer)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    answers: Mapped[dict[str, object]] = mapped_column(JSON)
