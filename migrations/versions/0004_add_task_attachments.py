"""Add private attachment metadata and durable object cleanup intents."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "task_attachments",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "task_id", sa.UUID(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.CheckConstraint("size BETWEEN 0 AND 10000000", name="ck_task_attachments_size"),
    )
    op.create_index("ix_task_attachments_task_id", "task_attachments", ["task_id"])
    op.create_table(
        "attachment_outbox",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("task_id", sa.UUID(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_attachment_outbox_due_at", "attachment_outbox", ["due_at"])
    op.execute("""
        CREATE FUNCTION enqueue_attachment_deletion() RETURNS trigger AS $$
        BEGIN
            INSERT INTO attachment_outbox (id, task_id, due_at)
            VALUES (OLD.id, OLD.task_id, clock_timestamp());
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER attachment_deleted AFTER DELETE ON task_attachments
        FOR EACH ROW EXECUTE FUNCTION enqueue_attachment_deletion()
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE task_attachments, attachment_outbox IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM task_attachments) OR EXISTS (SELECT 1 FROM attachment_outbox) THEN
                RAISE EXCEPTION 'Cannot downgrade to 0003 while attachments or cleanup intents exist.';
            END IF;
        END;
        $$
    """)
    op.execute("DROP TRIGGER attachment_deleted ON task_attachments")
    op.execute("DROP FUNCTION enqueue_attachment_deletion()")
    op.drop_table("attachment_outbox")
    op.drop_table("task_attachments")
