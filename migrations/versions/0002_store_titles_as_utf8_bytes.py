"""Store task and step titles as UTF-8 bytes."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("tasks", "task_steps"):
        op.alter_column(
            table, "title", type_=sa.LargeBinary(), postgresql_using="convert_to(title, 'UTF8')"
        )


def downgrade() -> None:
    for table in ("tasks", "task_steps"):
        # PostgreSQL rejects U+0000 in convert_from and rolls back the downgrade.
        op.alter_column(
            table,
            "title",
            type_=sa.String(length=200),
            postgresql_using="convert_from(title, 'UTF8')",
        )
