from collections.abc import Sequence
from datetime import datetime
from types import EllipsisType
from uuid import UUID, uuid4

from src.domain.step import Step
from src.domain.task import Task
from src.services.task_repository import TaskRepository


class TaskNotFoundError(LookupError):
    def __init__(self, task_id: UUID) -> None:
        super().__init__(f"Task {task_id} not found.")


class TaskService:
    def __init__(self, repository: TaskRepository) -> None:
        self.repository = repository

    def create(
        self, *, title: str, step_titles: Sequence[str] = (), due_at: datetime | None = None
    ) -> Task:
        steps = tuple(Step(id=uuid4(), title=step_title) for step_title in step_titles)
        task = Task(id=uuid4(), title=title, steps=steps, due_at=due_at)
        self.repository.add(task)
        return task

    def get(self, task_id: UUID) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise TaskNotFoundError(task_id)
        return task

    def list_all(self) -> list[Task]:
        return self.repository.list_all()

    def update(
        self,
        task_id: UUID,
        *,
        title: str | None = None,
        completed: bool | None = None,
        due_at: datetime | None | EllipsisType = ...,
    ) -> Task:
        task = self._get_for_update(task_id)
        return self._save(task.update(title=title, completed=completed, due_at=due_at))

    def update_step(self, task_id: UUID, step_id: UUID, *, completed: bool) -> Task:
        task = self._get_for_update(task_id)
        return self._save(task.update_step(step_id, completed=completed))

    def _get_for_update(self, task_id: UUID) -> Task:
        task = self.repository.get_for_update(task_id)
        if task is None:
            raise TaskNotFoundError(task_id)
        return task

    def _save(self, task: Task) -> Task:
        if not self.repository.update(task):
            raise TaskNotFoundError(task.id)
        return task

    def delete(self, task_id: UUID) -> tuple[UUID, ...]:
        attachment_ids = self.repository.delete(task_id)
        if attachment_ids is None:
            raise TaskNotFoundError(task_id)
        return attachment_ids
