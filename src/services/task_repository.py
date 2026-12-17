from typing import Protocol
from uuid import UUID

from src.domain.task import Task


class TaskRepository(Protocol):
    def add(self, task: Task) -> None: ...

    def get(self, task_id: UUID) -> Task | None: ...

    def get_for_update(self, task_id: UUID) -> Task | None:
        """Read the current state and reserve the write transaction until the update."""
        ...

    def list_all(self) -> list[Task]: ...

    def update(self, task: Task) -> bool: ...

    def delete(self, task_id: UUID) -> tuple[UUID, ...] | None:
        """Return the attachment IDs deleted by the commit, or None if the task was not found."""
        ...
