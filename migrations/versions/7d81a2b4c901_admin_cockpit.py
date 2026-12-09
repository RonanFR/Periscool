"""Administrator accounts, normalized names and year-specific catalogues.

Revision ID: 7d81a2b4c901
Revises: 24fadad45c9f
"""

from uuid import NAMESPACE_URL, uuid5

from alembic import context, op
import sqlalchemy as sa

revision = "7d81a2b4c901"
down_revision = "24fadad45c9f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError(
            "This data-preserving migration requires an online database."
        )
    connection = op.get_bind()
    students = sa.table(
        "students",
        sa.column("id", sa.Uuid()),
        sa.column("first_name", sa.String()),
        sa.column("last_name", sa.String()),
        sa.column("first_name_key", sa.String()),
        sa.column("last_name_key", sa.String()),
    )
    old_students = connection.execute(
        sa.select(students.c.id, students.c.first_name, students.c.last_name)
    ).all()
    keys = [
        (row.first_name.strip().casefold(), row.last_name.strip().casefold())
        for row in old_students
    ]
    if len(keys) != len(set(keys)):
        raise RuntimeError(
            "Duplicate student names: disambiguate names before upgrading."
        )
    years = list(
        connection.scalars(sa.text("SELECT id FROM scholar_years ORDER BY id"))
    )
    activities = sa.table(
        "activities",
        sa.column("id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("duration", sa.Integer()),
        sa.column("year_id", sa.Integer()),
        sa.column("name_key", sa.String()),
    )
    old_activities = connection.execute(
        sa.select(activities.c.id, activities.c.name, activities.c.duration)
    ).all()
    activity_keys = [row.name.strip().casefold() for row in old_activities]
    if len(activity_keys) != len(set(activity_keys)):
        raise RuntimeError(
            "Duplicate activity names: disambiguate names before upgrading."
        )
    if old_activities and not years:
        raise RuntimeError(
            "Create a school year before migrating the existing activity catalogue."
        )
    if any(row.duration <= 0 for row in old_activities):
        raise RuntimeError("Activity durations must be positive before upgrading.")
    op.add_column(
        "scholar_years",
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
    )
    connection.execute(
        sa.text(
            "INSERT INTO school_settings (id, active_year_id) SELECT 1, NULL WHERE NOT EXISTS (SELECT 1 FROM school_settings WHERE id = 1)"
        )
    )

    op.add_column("students", sa.Column("first_name_key", sa.String(300)))
    op.add_column("students", sa.Column("last_name_key", sa.String(300)))
    op.add_column(
        "students",
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
    )
    for row, key in zip(old_students, keys):
        connection.execute(
            students.update()
            .where(students.c.id == row.id)
            .values(
                first_name=row.first_name.strip(),
                last_name=row.last_name.strip(),
                first_name_key=key[0],
                last_name_key=key[1],
            )
        )
    with op.batch_alter_table("students") as batch:
        batch.alter_column(
            "first_name_key", existing_type=sa.String(300), nullable=False
        )
        batch.alter_column(
            "last_name_key", existing_type=sa.String(300), nullable=False
        )
        batch.create_unique_constraint(
            "uq_student_names", ["first_name_key", "last_name_key"]
        )

    op.add_column("activities", sa.Column("year_id", sa.Integer()))
    op.add_column("activities", sa.Column("name_key", sa.String(300)))
    for row in old_activities:
        connection.execute(
            activities.update()
            .where(activities.c.id == row.id)
            .values(
                year_id=years[0],
                name=row.name.strip(),
                name_key=row.name.strip().casefold(),
            )
        )
        for year in years[1:]:
            new_id = uuid5(NAMESPACE_URL, f"periscool:activity:{row.id}:{year}")
            connection.execute(
                activities.insert().values(
                    id=new_id,
                    year_id=year,
                    name=row.name.strip(),
                    name_key=row.name.strip().casefold(),
                    duration=row.duration,
                )
            )
            for table_name in ("activity_preferences", "activity_availability"):
                table = sa.table(
                    table_name,
                    sa.column("activity_id", sa.Uuid()),
                    sa.column("year_id", sa.Integer()),
                )
                connection.execute(
                    table.update()
                    .where(
                        table.c.activity_id == row.id,
                        table.c.year_id == year,
                    )
                    .values(activity_id=new_id)
                )
    with op.batch_alter_table("activities") as batch:
        batch.alter_column("year_id", existing_type=sa.Integer(), nullable=False)
        batch.alter_column("name_key", existing_type=sa.String(300), nullable=False)
        batch.create_foreign_key(
            "fk_activity_year", "scholar_years", ["year_id"], ["id"]
        )
        batch.create_unique_constraint("uq_activity_year_id", ["year_id", "id"])
        batch.create_unique_constraint("uq_activity_year_name", ["year_id", "name_key"])
        batch.create_check_constraint("ck_activity_duration", "duration > 0")
    for table_name, constraint in (
        ("activity_preferences", "fk_activity_preference_year"),
        ("activity_availability", "fk_activity_availability_year"),
    ):
        with op.batch_alter_table(table_name) as batch:
            batch.create_foreign_key(
                constraint, "activities", ["year_id", "activity_id"], ["year_id", "id"]
            )

    settings = connection.execute(
        sa.text("SELECT form_editing_enabled FROM student_form_settings WHERE id = 1")
    ).scalar()
    active_year = connection.execute(
        sa.text("SELECT active_year_id FROM school_settings WHERE id = 1")
    ).scalar()
    op.drop_table("student_form_settings")
    op.create_table(
        "student_form_settings",
        sa.Column(
            "year_id", sa.Integer(), sa.ForeignKey("scholar_years.id"), primary_key=True
        ),
        sa.Column(
            "form_editing_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    if active_year is not None:
        table = sa.table(
            "student_form_settings",
            sa.column("year_id", sa.Integer()),
            sa.column("form_editing_enabled", sa.Boolean()),
        )
        connection.execute(
            table.insert().values(
                year_id=active_year, form_editing_enabled=bool(settings)
            )
        )
    op.create_table(
        "admin_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("username", sa.String(100), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(300), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "admin_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column(
            "account_id", sa.Uuid(), sa.ForeignKey("admin_accounts.id"), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    # Year-local catalogues can diverge; merging them would destroy meaning.
    # Only an empty development database may be downgraded.
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT count(*) FROM activities")):
        raise RuntimeError(
            "Cannot merge year-specific catalogues. Restore a backup instead."
        )
    op.drop_table("admin_sessions")
    op.drop_table("admin_accounts")
    op.drop_table("student_form_settings")
    op.create_table(
        "student_form_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "form_editing_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.CheckConstraint("id = 1", name="ck_student_form_settings_singleton"),
    )
    for table_name, constraint in (
        ("activity_preferences", "fk_activity_preference_year"),
        ("activity_availability", "fk_activity_availability_year"),
    ):
        with op.batch_alter_table(table_name) as batch:
            batch.drop_constraint(constraint, type_="foreignkey")
    with op.batch_alter_table("activities") as batch:
        batch.drop_constraint("fk_activity_year", type_="foreignkey")
        batch.drop_constraint("uq_activity_year_id", type_="unique")
        batch.drop_constraint("uq_activity_year_name", type_="unique")
        batch.drop_constraint("ck_activity_duration", type_="check")
        batch.drop_column("year_id")
        batch.drop_column("name_key")
    with op.batch_alter_table("students") as batch:
        batch.drop_constraint("uq_student_names", type_="unique")
        batch.drop_column("first_name_key")
        batch.drop_column("last_name_key")
        batch.drop_column("version")
    with op.batch_alter_table("scholar_years") as batch:
        batch.drop_column("version")
