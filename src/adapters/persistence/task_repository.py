from uuid import UUID

from sqlalchemy import ForeignKey, UniqueConstraint, Uuid, delete, select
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
    steps: Mapped[list["StepRow"]] = relationship(lazy="joined", order_by="StepRow.position")

    def to_entity(self) -> Task:
        return Task(
            id=self.id,
            title=self.title,
            completed=self.completed,
            steps=tuple(step.to_entity() for step in self.steps),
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
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, task: Task) -> None:
        steps = [
            StepRow(id=step.id, position=position, title=step.title, completed=step.completed)
            for position, step in enumerate(task.steps)
        ]
        self.session.add(
            TaskRow(id=task.id, title=task.title, completed=task.completed, steps=steps)
        )
        self.session.commit()

    def get(self, task_id: UUID) -> Task | None:
        row = self.session.get(TaskRow, task_id)
        return row.to_entity() if row is not None else None

    def get_for_update(self, task_id: UUID) -> Task | None:
        locked_id = self.session.scalar(
            select(TaskRow.id).where(TaskRow.id == task_id).with_for_update(of=TaskRow)
        )
        if locked_id is None:
            return None

        # A new READ COMMITTED snapshot sees steps committed by the previous lock holder.
        row = self.session.scalars(
            select(TaskRow).where(TaskRow.id == locked_id).execution_options(populate_existing=True)
        ).unique().one()
        return row.to_entity()

    def list_all(self) -> list[Task]:
        rows = self.session.scalars(select(TaskRow).order_by(TaskRow.id)).unique()
        return [row.to_entity() for row in rows]

    def update(self, task: Task) -> bool:
        row = self.session.get(TaskRow, task.id)
        if row is None:
            return False
        row.title = task.title
        row.completed = task.completed
        step_states = {step.id: step.completed for step in task.steps}
        for step in row.steps:
            step.completed = step_states[step.id]
        self.session.commit()
        return True

    def delete(self, task_id: UUID) -> bool:
        result = self.session.execute(delete(TaskRow).where(TaskRow.id == task_id))
        self.session.commit()
        return result.rowcount == 1
