"""Create users and require a user owner for every task."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM tasks) THEN
                RAISE EXCEPTION 'Cannot upgrade to 0003 while unowned tasks exist.';
            END IF;
        END;
        $$
    """)
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.add_column("tasks", sa.Column("owner_id", sa.UUID(), nullable=False))
    op.create_foreign_key("fk_tasks_owner_id_users", "tasks", "users", ["owner_id"], ["id"])
    op.create_index("ix_tasks_owner_id", "tasks", ["owner_id"])


def downgrade() -> None:
    op.execute("LOCK TABLE tasks, users IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM tasks) OR EXISTS (SELECT 1 FROM users) THEN
                RAISE EXCEPTION 'Cannot downgrade to 0002 while tasks or users exist.';
            END IF;
        END;
        $$
    """)
    op.drop_index("ix_tasks_owner_id", table_name="tasks")
    op.drop_constraint("fk_tasks_owner_id_users", "tasks", type_="foreignkey")
    op.drop_column("tasks", "owner_id")
    op.drop_table("users")
