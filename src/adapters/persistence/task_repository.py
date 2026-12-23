from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import (
    DateTime,
    ForeignKey,
    UniqueConstraint,
    Uuid,
    any_,
    delete,
    literal,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from src.adapters.persistence.models import Base
from src.adapters.persistence.utf8_title import Utf8Title
from src.domain.step import Step
from src.domain.task import Task


class TaskRow(Base):
    __tablename__ = "tasks"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", name="fk_tasks_owner_id_users"), index=True
    )
    title: Mapped[str] = mapped_column(Utf8Title)
    completed: Mapped[bool]
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    steps: Mapped[list[StepRow]] = relationship(lazy="joined", order_by="StepRow.position")

    def to_entity(self) -> Task:
        return Task(
            id=self.id,
            title=self.title,
            completed=self.completed,
            steps=tuple(step.to_entity() for step in self.steps),
            due_at=self.due_at,
        )


class StepRow(Base):
    __tablename__ = "task_steps"
    __table_args__ = (UniqueConstraint("task_id", "position"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    position: Mapped[int]
    title: Mapped[str] = mapped_column(Utf8Title)
    completed: Mapped[bool]

    def to_entity(self) -> Step:
        return Step(id=self.id, title=self.title, completed=self.completed)


class SqlAlchemyTaskRepository:
    def __init__(self, session: Session, *, owner_id: UUID) -> None:
        self.session = session
        self.owner_id = owner_id

    def add(self, task: Task) -> None:
        steps = [
            StepRow(id=step.id, position=position, title=step.title, completed=step.completed)
            for position, step in enumerate(task.steps)
        ]
        self.session.add(
            TaskRow(
                id=task.id,
                owner_id=self.owner_id,
                title=task.title,
                completed=task.completed,
                steps=steps,
                due_at=task.due_at,
            )
        )
        self.session.commit()

    def get(self, task_id: UUID) -> Task | None:
        row = (
            self.session.scalars(
                select(TaskRow).where(TaskRow.id == task_id, TaskRow.owner_id == self.owner_id)
            )
            .unique()
            .one_or_none()
        )
        return row.to_entity() if row is not None else None

    def _lock_owned_task(self, task_id: UUID) -> UUID | None:
        return self.session.scalar(
            select(TaskRow.id)
            .where(TaskRow.id == task_id, TaskRow.owner_id == self.owner_id)
            .with_for_update(of=TaskRow)
        )

    def get_for_update(self, task_id: UUID) -> Task | None:
        locked_id = self._lock_owned_task(task_id)
        if locked_id is None:
            return None

        # A new READ COMMITTED snapshot sees steps committed by the previous lock holder.
        row = (
            self.session.scalars(
                select(TaskRow)
                .where(TaskRow.id == locked_id, TaskRow.owner_id == self.owner_id)
                .execution_options(populate_existing=True)
            )
            .unique()
            .one()
        )
        return row.to_entity()

    def list_all(self) -> list[Task]:
        rows = self.session.scalars(
            select(TaskRow)
            .where(TaskRow.owner_id == self.owner_id)
            .order_by(TaskRow.completed, TaskRow.due_at.asc().nulls_last(), TaskRow.id)
        ).unique()
        return [row.to_entity() for row in rows]

    def update(self, task: Task) -> bool:
        # A single UPDATE without RETURNING yields a CursorResult with the row count.
        result = cast(
            CursorResult,
            self.session.execute(
                update(TaskRow)
                .where(TaskRow.id == task.id, TaskRow.owner_id == self.owner_id)
                .values(title=task.title, completed=task.completed, due_at=task.due_at)
            ),
        )
        if result.rowcount != 1:
            return False

        step_ids_by_completion: dict[bool, list[UUID]] = {}
        for step in task.steps:
            step_ids_by_completion.setdefault(step.completed, []).append(step.id)
        for completed, step_ids in step_ids_by_completion.items():
            # Bind the IDs as one parameter even for tasks with many steps.
            self.session.execute(
                update(StepRow)
                .where(
                    StepRow.task_id == task.id,
                    StepRow.id == any_(literal(step_ids, type_=ARRAY(Uuid))),
                    StepRow.completed != completed,
                )
                .values(completed=completed)
            )
        self.session.commit()
        return True

    def delete(self, task_id: UUID) -> tuple[UUID, ...] | None:
        if self._lock_owned_task(task_id) is None:
            return None

        # The task lock excludes publishers. Lock its attachments against individual deletes
        # in a fresh READ COMMITTED snapshot before the cascade removes them.
        attachment_ids = tuple(
            self.session.scalars(
                text("SELECT id FROM task_attachments WHERE task_id = :task_id FOR UPDATE"),
                {"task_id": task_id},
            )
        )
        self.session.execute(
            delete(TaskRow).where(TaskRow.id == task_id, TaskRow.owner_id == self.owner_id)
        )
        self.session.commit()
        return attachment_ids
