from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import EllipsisType
from typing import Self
from uuid import UUID

from src.domain.step import Step
from src.domain.title import MAX_TITLE_LENGTH, normalize_title

__all__ = ["MAX_TITLE_LENGTH", "StepNotFoundError", "Task", "TaskCompletionControlledByStepsError"]


class StepNotFoundError(LookupError):
    def __init__(self, task_id: UUID, step_id: UUID) -> None:
        super().__init__(f"Step {step_id} not found in task {task_id}.")


class TaskCompletionControlledByStepsError(ValueError):
    def __init__(self) -> None:
        super().__init__(
            "Change step completion instead of setting completion for a task with steps."
        )


@dataclass(frozen=True, slots=True)
class Task:
    id: UUID
    title: str
    completed: bool = False
    steps: tuple[Step, ...] = ()
    due_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", normalize_title(self.title))
        if self.due_at is not None:
            if self.due_at.utcoffset() is None:
                raise ValueError("A task deadline requires an explicit time zone offset.")
            object.__setattr__(self, "due_at", self.due_at.astimezone(UTC))
        if self.steps:
            object.__setattr__(self, "completed", all(step.completed for step in self.steps))

    def update(
        self,
        *,
        title: str | None = None,
        completed: bool | None = None,
        due_at: datetime | None | EllipsisType = ...,
    ) -> Self:
        if self.steps and completed is not None:
            raise TaskCompletionControlledByStepsError()
        return replace(
            self,
            title=self.title if title is None else title,
            completed=self.completed if completed is None else completed,
            due_at=self.due_at if due_at is ... else due_at,
        )

    def update_step(self, step_id: UUID, *, completed: bool) -> Self:
        for index, step in enumerate(self.steps):
            if step.id == step_id:
                updated = replace(step, completed=completed)
                return replace(self, steps=(*self.steps[:index], updated, *self.steps[index + 1 :]))
        raise StepNotFoundError(self.id, step_id)
