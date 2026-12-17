from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Select, String, delete, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from src.adapters.persistence.attachment_outbox import AttachmentOutboxRow
from src.adapters.persistence.models import Base
from src.adapters.persistence.task_repository import TaskRow
from src.domain.attachment import (
    MAX_ATTACHMENT_NAME_LENGTH,
    MAX_ATTACHMENT_SIZE,
    MAX_ATTACHMENTS_PER_TASK,
    Attachment,
    AttachmentCountLimitError,
)
from src.services.attachment_service import AttachmentStorageError
from src.services.task_service import TaskNotFoundError


class AttachmentRow(Base):
    __tablename__ = "task_attachments"
    __table_args__ = (
        CheckConstraint(
            f"size BETWEEN 0 AND {MAX_ATTACHMENT_SIZE}", name="ck_task_attachments_size"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(MAX_ATTACHMENT_NAME_LENGTH))
    size: Mapped[int]

    def to_entity(self) -> Attachment:
        return Attachment(id=self.id, name=self.name, size=self.size)


class SqlAlchemyAttachmentRepository:
    def __init__(self, session: Session, *, owner_id: UUID) -> None:
        self.session = session
        self.owner_id = owner_id

    def _owned_task(self, task_id: UUID) -> Select[UUID]:
        return select(TaskRow.id).where(TaskRow.id == task_id, TaskRow.owner_id == self.owner_id)

    def list_all(self, task_id: UUID) -> list[Attachment]:
        rows = self.session.execute(
            self._owned_task(task_id)
            .add_columns(AttachmentRow)
            .outerjoin(AttachmentRow)
            .order_by(AttachmentRow.id)
        ).all()
        if not rows:
            raise TaskNotFoundError(task_id)
        return [row.to_entity() for _, row in rows if row is not None]

    def get(self, task_id: UUID, attachment_id: UUID) -> Attachment:
        row = self.session.scalar(
            select(AttachmentRow).where(
                AttachmentRow.id == attachment_id,
                AttachmentRow.task_id.in_(self._owned_task(task_id)),
            )
        )
        if row is None:
            raise TaskNotFoundError(task_id)
        return row.to_entity()

    def delete(self, task_id: UUID, attachment_id: UUID) -> None:
        deleted = self.session.scalar(
            delete(AttachmentRow)
            .where(
                AttachmentRow.id == attachment_id,
                AttachmentRow.task_id.in_(self._owned_task(task_id)),
            )
            .returning(AttachmentRow.id)
        )
        self.session.commit()
        if deleted is None:
            raise TaskNotFoundError(task_id)

    def _check_capacity(self, task_id: UUID, batch_size: int) -> None:
        count = self.session.scalar(
            select(func.count(AttachmentRow.id))
            .select_from(TaskRow)
            .outerjoin(AttachmentRow)
            .where(TaskRow.id == task_id, TaskRow.owner_id == self.owner_id)
            .group_by(TaskRow.id)
        )
        if count is None:
            raise TaskNotFoundError(task_id)
        if count + batch_size > MAX_ATTACHMENTS_PER_TASK:
            raise AttachmentCountLimitError()

    @contextmanager
    def publication(self, task_id: UUID, items: list[Attachment]) -> Iterator[None]:
        self._check_capacity(task_id, len(items))
        self.session.add_all(
            AttachmentOutboxRow(
                id=item.id, task_id=task_id, due_at=func.clock_timestamp() + timedelta(minutes=5)
            )
            for item in items
        )
        self.session.commit()

        with self.session.begin():
            reservations = self.session.scalars(
                select(AttachmentOutboxRow)
                .where(
                    AttachmentOutboxRow.task_id == task_id,
                    AttachmentOutboxRow.id.in_([item.id for item in items]),
                )
                .with_for_update()
            ).all()
            if len(reservations) != len(items):
                raise AttachmentStorageError()
            yield

            if self.session.scalar(self._owned_task(task_id).with_for_update()) is None:
                raise TaskNotFoundError(task_id)
            # Count in a new READ COMMITTED snapshot after waiting for competing publishers.
            self._check_capacity(task_id, len(items))
            self.session.add_all(
                AttachmentRow(id=item.id, task_id=task_id, name=item.name, size=item.size)
                for item in items
            )
            for reservation in reservations:
                self.session.delete(reservation)
