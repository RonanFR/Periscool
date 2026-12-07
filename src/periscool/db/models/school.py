from sqlalchemy import CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from periscool.db.models.base import Base


class SchoolSettings(Base):
    __tablename__ = "school_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_school_settings_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    active_year_id: Mapped[int | None] = mapped_column(
        ForeignKey("scholar_years.id", name="fk_school_settings_active_year")
    )


class SchoolClass(Base):
    __tablename__ = "school_classes"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
