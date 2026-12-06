"""Configure the active school year for parent forms.

Revision ID: 3a4f5c2e9b71
Revises: 1bd7352a5c20
Create Date: 2026-12-06 15:55:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "3a4f5c2e9b71"
down_revision: Union[str, Sequence[str], None] = "1bd7352a5c20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("parent_form_settings") as batch_op:
        batch_op.add_column(sa.Column("active_year_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_parent_form_settings_active_year",
            "scholar_years",
            ["active_year_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("parent_form_settings") as batch_op:
        batch_op.drop_constraint(
            "fk_parent_form_settings_active_year", type_="foreignkey"
        )
        batch_op.drop_column("active_year_id")
