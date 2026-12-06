"""Add parent form links, state, and submission audit.

Revision ID: 1bd7352a5c20
Revises: ef75d40f5c3b
Create Date: 2026-12-06 14:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "1bd7352a5c20"
down_revision: Union[str, Sequence[str], None] = "ef75d40f5c3b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "parent_form_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["student_id"], ["students.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_parent_form_links_student_id"),
        "parent_form_links",
        ["student_id"],
        unique=False,
    )
    op.create_index(
        "uq_parent_form_links_active_student",
        "parent_form_links",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "parent_form_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "parent_editing_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name="ck_parent_form_settings_singleton"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "parent_form_revisions",
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("year_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "version >= 0", name="ck_parent_form_revision_non_negative"
        ),
        sa.ForeignKeyConstraint(["student_id"], ["students.id"]),
        sa.ForeignKeyConstraint(["year_id"], ["scholar_years.id"]),
        sa.PrimaryKeyConstraint("student_id", "year_id"),
    )
    op.create_table(
        "parent_form_csrf_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("parent_form_link_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["parent_form_link_id"],
            ["parent_form_links.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_parent_form_csrf_tokens_parent_form_link_id"),
        "parent_form_csrf_tokens",
        ["parent_form_link_id"],
        unique=False,
    )
    op.create_table(
        "parent_form_submissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("parent_form_link_id", sa.Uuid(), nullable=False),
        sa.Column("year_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "revision > 0", name="ck_parent_form_submission_revision_positive"
        ),
        sa.ForeignKeyConstraint(
            ["parent_form_link_id"], ["parent_form_links.id"]
        ),
        sa.ForeignKeyConstraint(["year_id"], ["scholar_years.id"]),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("parent_form_submissions")
    op.drop_index(
        op.f("ix_parent_form_csrf_tokens_parent_form_link_id"),
        table_name="parent_form_csrf_tokens",
    )
    op.drop_table("parent_form_csrf_tokens")
    op.drop_table("parent_form_revisions")
    op.drop_table("parent_form_settings")
    op.drop_index(
        op.f("ix_parent_form_links_student_id"), table_name="parent_form_links"
    )
    op.drop_index(
        "uq_parent_form_links_active_student", table_name="parent_form_links"
    )
    op.drop_table("parent_form_links")
