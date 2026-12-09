from uuid import uuid4

import pytest

from src.domain.step import Step
from src.domain.title import MAX_TITLE_LENGTH


@pytest.mark.parametrize("title", ["x", "x" * MAX_TITLE_LENGTH])
def test_step_trims_valid_title_and_starts_pending(title: str) -> None:
    step_id = uuid4()
    step = Step(id=step_id, title=f" {title}\t")

    assert step.id == step_id
    assert step.title == title
    assert step.completed is False


@pytest.mark.parametrize("title", ["", " \t\n ", "x" * (MAX_TITLE_LENGTH + 1)])
def test_step_rejects_invalid_title(title: str) -> None:
    with pytest.raises(ValueError, match="Title must have"):
        Step(id=uuid4(), title=title)
