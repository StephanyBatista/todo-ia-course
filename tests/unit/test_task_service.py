from collections.abc import Callable
from datetime import datetime
from uuid import UUID, uuid4

import pytest

from src.domain.task import StepNotFoundError, Task, TaskCompletionControlledByStepsError
from src.services.task_service import TaskNotFoundError, TaskService


class InMemoryTaskRepository:
    def __init__(self) -> None:
        self.tasks: dict[UUID, Task] = {}
        self.attachment_ids: dict[UUID, tuple[UUID, ...]] = {}

    def add(self, task: Task) -> None:
        self.tasks[task.id] = task

    def get(self, task_id: UUID) -> Task | None:
        return self.tasks.get(task_id)

    def get_for_update(self, task_id: UUID) -> Task | None:
        return self.get(task_id)

    def list_all(self) -> list[Task]:
        return list(self.tasks.values())

    def update(self, task: Task) -> bool:
        if task.id not in self.tasks:
            return False
        self.tasks[task.id] = task
        return True

    def delete(self, task_id: UUID) -> tuple[UUID, ...] | None:
        if self.tasks.pop(task_id, None) is None:
            return None
        return self.attachment_ids.pop(task_id, ())


@pytest.fixture
def repository() -> InMemoryTaskRepository:
    return InMemoryTaskRepository()


@pytest.fixture
def service(repository: InMemoryTaskRepository) -> TaskService:
    return TaskService(repository)


def test_create_persists_valid_tasks_with_unique_ids(
    service: TaskService, repository: InMemoryTaskRepository
) -> None:
    first = service.create(title="  Ler um livro  ")
    second = service.create(title="Ler um livro")

    assert first.id != second.id
    assert first.title == second.title == "Ler um livro"
    assert first.completed is False
    assert repository.tasks == {first.id: first, second.id: second}


def test_create_does_not_save_an_invalid_task(service: TaskService) -> None:
    with pytest.raises(ValueError):
        service.create(title="  ")

    assert service.list_all() == []


def test_create_persists_steps_in_order_with_unique_ids(service: TaskService) -> None:
    task = service.create(title="Ler", step_titles=["  Escolher ", "Ler", "Ler"])

    assert [step.title for step in task.steps] == ["Escolher", "Ler", "Ler"]
    assert len({step.id for step in task.steps}) == 3
    assert not any(step.completed for step in task.steps)
    assert task.completed is False
    assert service.get(task.id) == task


def test_create_does_not_save_a_task_with_an_invalid_step(service: TaskService) -> None:
    with pytest.raises(ValueError):
        service.create(title="Ler", step_titles=["Escolher", "  "])

    assert service.list_all() == []


def test_service_updates_due_at(service: TaskService) -> None:
    past = datetime.fromisoformat("2001-07-20T23:30:00-03:00")
    future = datetime.fromisoformat("2099-07-20T18:00:00Z")
    task = service.create(title="Ler", due_at=past)

    assert service.get(task.id).due_at == past
    assert service.update(task.id, title="Reler").due_at == past
    assert service.update(task.id, completed=True).due_at == past
    assert service.update(task.id, completed=False).due_at == past
    assert service.update(task.id, due_at=future).due_at == future
    assert service.update(task.id, due_at=None).due_at is None
    assert service.get(task.id).due_at is None
    assert service.update(task.id, due_at=past).due_at == past


def test_invalid_deadline_is_atomic(service: TaskService) -> None:
    naive = datetime(2026, 7, 20)
    with pytest.raises(ValueError):
        service.create(title="Não salvar", due_at=naive)
    assert service.list_all() == []

    task = service.create(title="Ler", due_at=datetime.fromisoformat("2026-07-20T18:00:00Z"))
    with pytest.raises(ValueError):
        service.update(task.id, title="Não salvar", due_at=naive)
    assert service.get(task.id) == task


def test_deadline_survives_step_completion_and_reopening(service: TaskService) -> None:
    deadline = datetime.fromisoformat("2026-07-20T18:00:00Z")
    task = service.create(title="Ler", step_titles=["Escolher"])
    scheduled = service.update(task.id, due_at=deadline)
    with pytest.raises(TaskCompletionControlledByStepsError):
        service.update(task.id, due_at=None, completed=True)
    assert service.get(task.id) == scheduled

    finished = service.update_step(task.id, task.steps[0].id, completed=True)
    assert finished.completed and finished.due_at == deadline
    reopened = service.update_step(task.id, task.steps[0].id, completed=False)
    assert not reopened.completed and reopened.due_at == deadline


def test_get_returns_the_requested_task(service: TaskService) -> None:
    service.create(title="Outra tarefa")
    task = service.create(title="Ler um livro")

    assert service.get(task.id) == task


def test_list_returns_all_tasks_or_an_empty_list(service: TaskService) -> None:
    assert service.list_all() == []
    first = service.create(title="Ler um livro")
    second = service.create(title="Comprar pão")

    assert {task.id: task for task in service.list_all()} == {first.id: first, second.id: second}


def test_update_changes_only_supplied_fields(service: TaskService) -> None:
    task = service.create(title="Ler")

    completed = service.update(task.id, completed=True)
    assert completed == Task(id=task.id, title="Ler", completed=True)

    renamed = service.update(task.id, title="  Reler  ")
    assert renamed == Task(id=task.id, title="Reler", completed=True)

    reopened = service.update(task.id, completed=False)
    assert reopened == Task(id=task.id, title="Reler", completed=False)
    assert service.get(task.id) == reopened


def test_update_does_not_save_invalid_changes(service: TaskService) -> None:
    task = service.create(title="Ler")

    with pytest.raises(ValueError):
        service.update(task.id, title=" ", completed=True)

    assert service.get(task.id) == task


def test_update_reports_task_deleted_after_read(
    service: TaskService, repository: InMemoryTaskRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = service.create(title="Ler")
    get = repository.get

    def get_then_delete(task_id: UUID) -> Task | None:
        found = get(task_id)
        repository.delete(task_id)
        return found

    monkeypatch.setattr(repository, "get", get_then_delete)

    with pytest.raises(TaskNotFoundError, match=str(task.id)):
        service.update(task.id, completed=True)


def test_completing_all_steps_completes_task_and_reopening_one_reopens_it(
    service: TaskService,
) -> None:
    task = service.create(title="Ler", step_titles=["Escolher", "Ler"])
    first, second = task.steps

    partial = service.update_step(task.id, second.id, completed=True)
    assert partial.steps[0] == first
    assert partial.steps[1].completed is True
    assert partial.completed is False

    finished = service.update_step(task.id, first.id, completed=True)
    assert all(step.completed for step in finished.steps)
    assert finished.completed is True
    assert service.update_step(task.id, first.id, completed=True) == finished

    reopened = service.update_step(task.id, second.id, completed=False)
    assert reopened.steps == (finished.steps[0], second)
    assert reopened.completed is False
    assert service.get(task.id) == reopened


def test_task_with_steps_can_be_renamed_but_not_set_completed_manually(
    service: TaskService,
) -> None:
    task = service.create(title="Ler", step_titles=["Escolher"])

    with pytest.raises(TaskCompletionControlledByStepsError):
        service.update(task.id, title="Não salvar", completed=True)
    assert service.get(task.id) == task

    finished = service.update_step(task.id, task.steps[0].id, completed=True)
    with pytest.raises(TaskCompletionControlledByStepsError):
        service.update(task.id, completed=False)

    renamed = service.update(task.id, title="Reler")
    assert renamed.title == "Reler"
    assert renamed.completed is True
    assert renamed.steps == finished.steps


@pytest.mark.parametrize("use_foreign_step", [False, True])
def test_step_updates_reject_missing_steps_and_steps_from_other_tasks(
    service: TaskService, use_foreign_step: bool
) -> None:
    task = service.create(title="Ler", step_titles=["Escolher"])
    other = service.create(title="Comprar pão", step_titles=["Ir à padaria"])
    step_id = other.steps[0].id if use_foreign_step else uuid4()

    with pytest.raises(StepNotFoundError, match=str(step_id)):
        service.update_step(task.id, step_id, completed=True)

    assert service.get(task.id) == task
    assert service.get(other.id) == other


def test_delete_removes_only_the_requested_task(service: TaskService) -> None:
    first = service.create(title="Ler")
    second = service.create(title="Comprar pão")

    assert service.delete(first.id) == ()
    assert service.list_all() == [second]


def test_delete_returns_only_ids_of_cascaded_attachments(
    service: TaskService, repository: InMemoryTaskRepository
) -> None:
    task = service.create(title="Ler")
    ids = (uuid4(), uuid4())
    repository.attachment_ids[task.id] = ids

    assert service.delete(task.id) == ids
    with pytest.raises(TaskNotFoundError):
        service.delete(task.id)


@pytest.mark.parametrize("operation", ["get", "update", "update_step", "delete"])
def test_operations_on_missing_tasks_raise_not_found(service: TaskService, operation: str) -> None:
    missing_id = uuid4()
    actions: dict[str, Callable[[], Task | tuple[UUID, ...]]] = {
        "get": lambda: service.get(missing_id),
        "update": lambda: service.update(missing_id, completed=True),
        "update_step": lambda: service.update_step(missing_id, uuid4(), completed=True),
        "delete": lambda: service.delete(missing_id),
    }

    with pytest.raises(TaskNotFoundError, match=str(missing_id)):
        actions[operation]()
