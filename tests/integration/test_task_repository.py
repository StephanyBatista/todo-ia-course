from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from time import monotonic, sleep
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from src.adapters.persistence.task_repository import SqlAlchemyTaskRepository
from src.domain.task import Task
from src.services.task_service import TaskService


def test_repository_cannot_read_lock_update_or_delete_another_owners_task(
    database_engine: Engine,
    owner_id: UUID,
    anonymous_client: TestClient,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
) -> None:
    other_owner_id, _ = account_factory(anonymous_client, "other-repository@example.com")
    with Session(database_engine) as session:
        owner_repository = SqlAlchemyTaskRepository(session, owner_id=owner_id)
        task = TaskService(owner_repository).create(title="Ler", step_titles=["Escolher"])
        other_repository = SqlAlchemyTaskRepository(session, owner_id=other_owner_id)
        assert other_repository.get(task.id) is None
        assert other_repository.get_for_update(task.id) is None
        assert other_repository.update(task.update_step(task.steps[0].id, completed=True)) is False
        assert other_repository.delete(task.id) is False
        assert owner_repository.get(task.id) == task


def test_get_for_update_waits_for_row_lock_then_reads_committed_steps(
    database_engine: Engine, owner_id: UUID
) -> None:
    backend_pid = text("SELECT pg_backend_pid()")
    second_pid: Future[int] = Future()
    with ThreadPoolExecutor(max_workers=1) as executor:
        with Session(database_engine) as first_session:
            first_repository = SqlAlchemyTaskRepository(first_session, owner_id=owner_id)
            task = TaskService(first_repository).create(title="Ler", step_titles=["Escolher", "Ler"])
            first_step, second_step = task.steps
            first_pid = first_session.execute(backend_pid).scalar_one()
            isolation = first_session.execute(text("SHOW transaction_isolation")).scalar_one()
            assert isolation == "read committed"
            locked_task = first_repository.get_for_update(task.id)
            assert locked_task is not None
            assert locked_task == task

            def complete_second_step() -> Task:
                with Session(database_engine) as second_session:
                    second_session.execute(text("SET LOCAL statement_timeout = '15s'"))
                    second_pid.set_result(second_session.execute(backend_pid).scalar_one())
                    repository = SqlAlchemyTaskRepository(second_session, owner_id=owner_id)
                    return TaskService(repository).update_step(task.id, second_step.id, completed=True)

            second_update = executor.submit(complete_second_step)
            waiting_pid = second_pid.result(timeout=5)
            assert waiting_pid != first_pid
            with database_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    blockers = observer.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": waiting_pid}
                    ).scalar_one()
                    if first_pid in blockers:
                        break
                    if second_update.done():
                        second_update.result()
                        pytest.fail("The second update finished before the first released its lock.")
                    sleep(0.02)
                else:
                    pytest.fail("PostgreSQL did not report the second session waiting for the first.")

            assert first_repository.update(locked_task.update_step(first_step.id, completed=True))

        updated_task = second_update.result(timeout=10)

    assert updated_task.completed is True
    assert [step.completed for step in updated_task.steps] == [True, True]
    with Session(database_engine) as session:
        assert SqlAlchemyTaskRepository(session, owner_id=owner_id).get(task.id) == updated_task
