from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from time import monotonic, sleep
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import Connection, ExecutionContext
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.orm import Session

from src.adapters.persistence.database import create_postgresql_engine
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


@pytest.mark.parametrize(
    ("datestyle", "deadline"),
    [("SQL,DMY", "2026-07-20T18:00:00Z"), ("ISO,YMD", "0001-01-01T00:00:00Z")],
)
def test_deadline_round_trips_with_non_default_database_settings(
    database_engine: Engine, owner_id: UUID, datestyle: str, deadline: str
) -> None:
    url = database_engine.url.update_query_dict(
        {"options": f"-c DateStyle={datestyle} -c TimeZone=Etc/GMT+3 -c application_name=task_test"}
    )
    engine = create_postgresql_engine(url)
    try:
        with Session(engine) as session:
            repository = SqlAlchemyTaskRepository(session, owner_id=owner_id)
            service = TaskService(repository)
            created = service.create(title="Ler", due_at=datetime.fromisoformat(deadline))
            assert service.list_all() == [created]
            assert session.execute(text("SHOW application_name")).scalar_one() == "task_test"
    finally:
        engine.dispose()


def test_repository_orders_tasks_by_completion_deadline_and_id(
    database_engine: Engine, owner_id: UUID
) -> None:
    early = datetime.fromisoformat("2026-07-20T18:00:00Z")
    same = datetime.fromisoformat("2026-07-20T15:00:00-03:00")
    late = datetime.fromisoformat("2026-07-20T19:00:00Z")
    tie_low = Task(id=UUID(int=6), title="A", due_at=early)
    tie_high = Task(id=UUID(int=7), title="B", due_at=same)
    later = Task(id=UUID(int=5), title="C", due_at=late)
    undated = Task(id=UUID(int=4), title="D")
    done_early = Task(id=UUID(int=3), title="E", completed=True, due_at=early)
    done_late = Task(id=UUID(int=2), title="F", completed=True, due_at=late)
    done_undated = Task(id=UUID(int=1), title="G", completed=True)
    expected = [tie_low, tie_high, later, undated, done_early, done_late, done_undated]

    with Session(database_engine) as session:
        repository = SqlAlchemyTaskRepository(session, owner_id=owner_id)
        for task in sorted(expected, key=lambda task: task.id, reverse=True):
            repository.add(task)

    for _ in range(2):
        with Session(database_engine) as session:
            repository = SqlAlchemyTaskRepository(session, owner_id=owner_id)
            assert repository.list_all() == expected


@pytest.mark.parametrize(
    ("step_changes", "expected_step_writes"),
    [((), 0), (((0, False), (1, True), (2, True)), 3)],
    ids=["rename", "mixed-completion"],
)
def test_update_batches_step_writes_without_rewriting_unchanged_steps(
    database_engine: Engine,
    owner_id: UUID,
    step_changes: tuple[tuple[int, bool], ...],
    expected_step_writes: int,
) -> None:
    with database_engine.connect() as connection, Session(connection) as session:
        repository = SqlAlchemyTaskRepository(session, owner_id=owner_id)
        service = TaskService(repository)
        task = service.create(
            title="Ler", step_titles=["Escolher", "Abrir", "Ler", "Revisar", "Guardar"]
        )
        service.update_step(task.id, task.steps[0].id, completed=True)
        locked_task = repository.get_for_update(task.id)
        assert locked_task is not None
        updated_task = locked_task.update(title="Reler")
        for index, completed in step_changes:
            updated_task = updated_task.update_step(task.steps[index].id, completed=completed)

        update_rowcounts: list[int] = []

        @event.listens_for(connection, "after_cursor_execute")
        def record_updates(
            _connection: Connection,
            cursor: DBAPICursor,
            _statement: str,
            _parameters: object,
            context: ExecutionContext,
            _executemany: bool,
        ) -> None:
            if context.isupdate:
                update_rowcounts.append(cursor.rowcount)

        assert repository.update(updated_task)
        assert repository.get(task.id) == updated_task
        assert sum(update_rowcounts) == 1 + expected_step_writes  # includes the task row
        assert len(update_rowcounts) <= 3  # task plus at most one batch per completion state


def test_get_for_update_waits_for_row_lock_then_reads_committed_steps(
    database_engine: Engine, owner_id: UUID
) -> None:
    deadline = datetime.fromisoformat("2026-07-20T18:00:00Z")
    backend_pid = text("SELECT pg_backend_pid()")
    second_pid: Future[int] = Future()
    with ThreadPoolExecutor(max_workers=1) as executor:
        with Session(database_engine) as first_session:
            first_repository = SqlAlchemyTaskRepository(first_session, owner_id=owner_id)
            task = TaskService(first_repository).create(
                title="Ler", step_titles=["Escolher", "Ler"]
            )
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
                    return TaskService(repository).update_step(
                        task.id, second_step.id, completed=True
                    )

            second_update = executor.submit(complete_second_step)
            waiting_pid = second_pid.result(timeout=5)
            assert waiting_pid != first_pid
            with database_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as observer:
                wait_until = monotonic() + 5
                while monotonic() < wait_until:
                    blockers = observer.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": waiting_pid}
                    ).scalar_one()
                    if first_pid in blockers:
                        break
                    if second_update.done():
                        second_update.result()
                        pytest.fail(
                            "The second update finished before the first released its lock."
                        )
                    sleep(0.02)
                else:
                    pytest.fail(
                        "PostgreSQL did not report the second session waiting for the first."
                    )

            assert first_repository.update(
                locked_task.update(due_at=deadline).update_step(first_step.id, completed=True)
            )

        updated_task = second_update.result(timeout=10)

    assert updated_task.completed is True
    assert updated_task.due_at == deadline
    assert [step.completed for step in updated_task.steps] == [True, True]
    with Session(database_engine) as session:
        assert SqlAlchemyTaskRepository(session, owner_id=owner_id).get(task.id) == updated_task
