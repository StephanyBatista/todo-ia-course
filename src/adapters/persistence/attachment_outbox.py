from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import DateTime, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from src.adapters.persistence.models import Base
from src.services.attachment_service import AttachmentStorageError, ObjectStore

_BATCH_SIZE = 10


class AttachmentOutboxRow(Base):
    __tablename__ = "attachment_outbox"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID]
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AttachmentOutbox:
    def __init__(self, session_factory: Callable[[], Session], store: ObjectStore) -> None:
        self.session_factory = session_factory
        self.store = store

    def drain_deleted(self, task_id: UUID, attachment_id: UUID | None = None) -> int:
        if attachment_id is not None:
            return self.drain(task_id, only_ids=[attachment_id])

        # Freeze the newest due intents before older reservations can take a cascade's slots.
        recent = (
            select(AttachmentOutboxRow.id)
            .where(AttachmentOutboxRow.task_id == task_id, AttachmentOutboxRow.due_at <= func.now())
            .order_by(AttachmentOutboxRow.due_at.desc(), AttachmentOutboxRow.id)
            .limit(_BATCH_SIZE)
            .with_for_update(skip_locked=True)
        )
        with self.session_factory() as session:
            ids = session.scalars(recent).all()
        return self.drain(task_id, only_ids=ids)

    def drain(self, task_id: UUID | None = None, *, only_ids: Sequence[UUID] | None = None) -> int:
        next_due = (
            select(AttachmentOutboxRow)
            .where(AttachmentOutboxRow.due_at <= func.now())
            .order_by(AttachmentOutboxRow.due_at, AttachmentOutboxRow.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if task_id is not None:
            next_due = next_due.where(AttachmentOutboxRow.task_id == task_id)

        attempts = _BATCH_SIZE
        if only_ids is not None:
            next_due = next_due.where(AttachmentOutboxRow.id.in_(only_ids))
            attempts = min(attempts, len(only_ids))

        resolved = 0
        for _ in range(attempts):
            with self.session_factory() as session, session.begin():
                intent = session.scalar(next_due)
                if intent is None:
                    break
                try:
                    self.store.delete(intent.id)
                except AttachmentStorageError:
                    intent.due_at = func.clock_timestamp() + timedelta(seconds=30)
                else:
                    session.delete(intent)
                    resolved += 1
        return resolved
