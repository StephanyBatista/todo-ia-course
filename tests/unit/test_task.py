from uuid import uuid4

import pytest

from src.domain.step import Step
from src.domain.task import MAX_TITLE_LENGTH, Task


def test_task_trims_title_and_starts_incomplete() -> None:
    task_id = uuid4()

    task = Task(id=task_id, title="  Comprar pão\t")

    assert task.id == task_id
    assert task.title == "Comprar pão"
    assert task.completed is False
    assert task.steps == ()


@pytest.mark.parametrize("step_completed", [False, True])
def test_task_derives_completion_from_nonempty_steps(step_completed: bool) -> None:
    step = Step(id=uuid4(), title="Preparar", completed=step_completed)
    task = Task(id=uuid4(), title="Executar", completed=not step_completed, steps=(step,))

    assert task.completed is step_completed


@pytest.mark.parametrize("title", ["x", "x" * MAX_TITLE_LENGTH])
def test_task_accepts_title_at_length_limits(title: str) -> None:
    assert Task(id=uuid4(), title=f" {title} ").title == title


@pytest.mark.parametrize("title", ["", " \t\n ", "x" * (MAX_TITLE_LENGTH + 1)])
def test_task_rejects_invalid_title(title: str) -> None:
    with pytest.raises(ValueError, match="Title must have"):
        Task(id=uuid4(), title=title)
