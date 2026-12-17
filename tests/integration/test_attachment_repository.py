from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier
from typing import BinaryIO
from uuid import UUID, uuid4

import pytest
from psycopg.errors import CheckViolation
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from src.adapters.persistence.attachment_outbox import AttachmentOutbox
from src.adapters.persistence.attachment_repository import SqlAlchemyAttachmentRepository
from src.adapters.persistence.task_repository import SqlAlchemyTaskRepository
from src.domain.attachment import Attachment, AttachmentCountLimitError
from src.services.attachment_service import AttachmentService, AttachmentStorageError, Upload
from src.services.task_service import TaskNotFoundError, TaskService


class MemoryStore:
    def __init__(self) -> None:
        self.objects: dict[UUID, bytes] = {}
        self.unavailable: UUID | None = None

    def put(self, key: UUID, stream: BinaryIO) -> None:
        self.objects[key] = stream.read()

    def get(self, key: UUID) -> bytes:
        return self.objects[key]

    def delete(self, key: UUID) -> None:
        if key == self.unavailable:
            raise AttachmentStorageError()
        self.objects.pop(key, None)


@pytest.fixture
def session(database_engine: Engine) -> Iterator[Session]:
    with Session(database_engine) as session:
        yield session


@pytest.fixture
def repo(session: Session, owner_id: UUID) -> SqlAlchemyAttachmentRepository:
    return SqlAlchemyAttachmentRepository(session, owner_id=owner_id)


@pytest.fixture
def tasks(session: Session, owner_id: UUID) -> TaskService:
    return TaskService(SqlAlchemyTaskRepository(session, owner_id=owner_id))


@pytest.fixture
def task_id(tasks: TaskService) -> UUID:
    return tasks.create(title="Ler", step_titles=["Abrir"]).id


def attachment() -> Attachment:
    return Attachment(id=uuid4(), name="proof.pdf", size=1)


def pending(session: Session, task_id: UUID) -> set[UUID]:
    return set(
        session.scalars(
            text("SELECT id FROM attachment_outbox WHERE task_id = :id"), {"id": task_id}
        )
    )


def test_publish_and_delete(
    repo: SqlAlchemyAttachmentRepository, task_id: UUID, database_engine: Engine, owner_id: UUID
) -> None:
    first = Attachment(id=UUID(int=1), name="é" * 255, size=0)
    second = Attachment(id=UUID(int=2), name="large", size=10_000_000)
    assert repo.list_all(task_id) == []
    with repo.publication(task_id, [second, first]), Session(database_engine) as observer:
        reader = SqlAlchemyAttachmentRepository(observer, owner_id=owner_id)
        assert reader.list_all(task_id) == []
        assert pending(observer, task_id) == {first.id, second.id}
        unlocked = text("SELECT id FROM attachment_outbox FOR UPDATE SKIP LOCKED")
        assert observer.execute(unlocked).all() == []
    assert repo.list_all(task_id) == [first, second]
    assert repo.get(task_id, first.id) == first
    assert not pending(repo.session, task_id)
    repo.delete(task_id, first.id)
    with Session(database_engine) as observer:
        reader = SqlAlchemyAttachmentRepository(observer, owner_id=owner_id)
        assert reader.list_all(task_id) == [second]
        assert pending(observer, task_id) == {first.id}
    with pytest.raises(TaskNotFoundError):
        repo.delete(task_id, first.id)


@pytest.mark.parametrize("size", [-1, 10_000_001])
def test_size_constraint(session: Session, task_id: UUID, size: int) -> None:
    with pytest.raises(IntegrityError) as error:
        session.execute(
            text(
                "INSERT INTO task_attachments (id, task_id, name, size) "
                "VALUES (:id, :task, 'x', :size)"
            ),
            {"id": uuid4(), "task": task_id, "size": size},
        )
    assert isinstance(error.value.orig, CheckViolation)


def test_foreign_missing_and_mismatched_pairs(
    repo: SqlAlchemyAttachmentRepository, session: Session, tasks: TaskService, task_id: UUID
) -> None:
    item = attachment()
    with repo.publication(task_id, [item]):
        pass
    other = SqlAlchemyAttachmentRepository(session, owner_id=uuid4())
    mismatched_id = tasks.create(title="Outra").id
    for repository, target in [(other, task_id), (repo, uuid4()), (repo, mismatched_id)]:
        if target != mismatched_id:
            with pytest.raises(TaskNotFoundError):
                repository.list_all(target)
            with pytest.raises(TaskNotFoundError), repository.publication(target, [attachment()]):
                pytest.fail("Unauthorized upload")
        with pytest.raises(TaskNotFoundError) as read:
            repository.get(target, item.id)
        with pytest.raises(TaskNotFoundError) as delete:
            repository.delete(target, item.id)
        assert str(read.value) == str(delete.value) == str(TaskNotFoundError(target))
    assert repo.list_all(task_id) == [item]
    assert session.scalar(text("SELECT count(*) FROM attachment_outbox")) == 0


def test_last_slot_race(
    repo: SqlAlchemyAttachmentRepository, task_id: UUID, owner_id: UUID, database_engine: Engine
) -> None:
    with repo.publication(task_id, [attachment() for _ in range(9)]):
        pass
    barrier = Barrier(2, timeout=10)

    def publish(item: Attachment) -> str:
        with Session(database_engine) as session:
            repository = SqlAlchemyAttachmentRepository(session, owner_id=owner_id)
            try:
                with repository.publication(task_id, [item]):
                    barrier.wait()
            except AttachmentCountLimitError:
                return "limit"
            return "published"

    items = [attachment(), attachment()]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(publish, items))
    assert sorted(results) == ["limit", "published"]
    assert len(repo.list_all(task_id)) == 10
    with pytest.raises(AttachmentCountLimitError), repo.publication(task_id, [attachment()]):
        pytest.fail("No free slots before PUT")
    assert pending(repo.session, task_id) == {items[results.index("limit")].id}


def test_task_deleted_during_upload(
    repo: SqlAlchemyAttachmentRepository, task_id: UUID, database_engine: Engine, owner_id: UUID
) -> None:
    item = attachment()
    with (
        pytest.raises(TaskNotFoundError),
        repo.publication(task_id, [item]),
        Session(database_engine) as session,
    ):
        session.execute(text("SET LOCAL lock_timeout = '3s'"))
        TaskService(SqlAlchemyTaskRepository(session, owner_id=owner_id)).delete(task_id)
    assert pending(repo.session, task_id) == {item.id}


def test_cascade_rollback(
    repo: SqlAlchemyAttachmentRepository, session: Session, tasks: TaskService, task_id: UUID
) -> None:
    items = [attachment(), attachment()]
    with repo.publication(task_id, items):
        pass
    session.execute(text("DELETE FROM tasks WHERE id = :id"), {"id": task_id})
    session.rollback()
    assert not pending(session, task_id)
    assert set(repo.list_all(task_id)) == set(items)
    tasks.delete(task_id)
    assert pending(session, task_id) == {item.id for item in items}


def test_stale_reservation(
    repo: SqlAlchemyAttachmentRepository, session: Session, task_id: UUID, database_engine: Engine
) -> None:
    store = MemoryStore()

    @event.listens_for(session, "after_commit", once=True)
    def consume_one_reservation(_session: Session) -> None:
        with database_engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE attachment_outbox SET due_at = now() "
                "WHERE id = (SELECT id FROM attachment_outbox LIMIT 1)"
            )
        assert AttachmentOutbox(sessionmaker(database_engine), store).drain() == 1

    uploads = [Upload("test", 1, BytesIO(b"x")) for _ in range(2)]
    with pytest.raises(AttachmentStorageError):
        AttachmentService(repo, store).upload(task_id, uploads)
    assert store.objects == {}
    assert repo.list_all(task_id) == []
    assert len(pending(session, task_id)) == 1


def test_interrupted_upload_retains_future_reservations(
    repo: SqlAlchemyAttachmentRepository, task_id: UUID, session: Session, database_engine: Engine
) -> None:
    items = [attachment(), attachment()]
    with pytest.raises(AttachmentStorageError), repo.publication(task_id, items):
        raise AttachmentStorageError()
    assert repo.list_all(task_id) == []
    assert pending(session, task_id) == {item.id for item in items}
    assert session.scalar(
        text(
            "SELECT bool_and(due_at - now() BETWEEN interval '295 seconds' "
            "AND interval '5 minutes') FROM attachment_outbox"
        )
    )
    assert AttachmentOutbox(sessionmaker(database_engine), MemoryStore()).drain() == 0


def test_drain_retry(
    repo: SqlAlchemyAttachmentRepository, task_id: UUID, session: Session, database_engine: Engine
) -> None:
    store = MemoryStore()
    service = AttachmentService(repo, store)
    first, second = service.upload(task_id, [Upload("test", 1, BytesIO(b"x")) for _ in range(2)])
    service.delete(task_id, first.id)
    service.delete(task_id, second.id)
    store.unavailable = first.id
    factory = sessionmaker(database_engine)
    assert AttachmentOutbox(factory, store).drain(task_id) == 1
    assert store.objects == {first.id: b"x"}
    assert pending(session, task_id) == {first.id}
    assert session.scalar(
        text(
            "SELECT due_at - now() BETWEEN interval '25 seconds' AND interval '30 seconds' "
            "FROM attachment_outbox"
        )
    )
    store.unavailable = None
    restarted = AttachmentOutbox(factory, store)
    assert restarted.drain() == 0
    session.execute(text("UPDATE attachment_outbox SET due_at = now()"))
    session.commit()
    assert restarted.drain() == 1
    assert not pending(session, task_id)
    assert store.objects == {}


def test_drain_skips_locked_filters_task_and_limits_oldest_first(
    task_id: UUID, session: Session, database_engine: Engine
) -> None:
    store = MemoryStore()
    keys = [uuid4() for _ in range(13)]
    for index, key in enumerate(keys):
        store.objects[key] = b"x"
        session.execute(
            text(
                "INSERT INTO attachment_outbox (id, task_id, due_at) "
                "VALUES (:key, :task, now() - :age * interval '1 minute')"
            ),
            {"key": key, "task": task_id if index else uuid4(), "age": 13 - index},
        )
    session.commit()
    outbox = AttachmentOutbox(sessionmaker(database_engine), store)
    with ThreadPoolExecutor(max_workers=1) as executor, session.begin():
        session.execute(
            text("SELECT id FROM attachment_outbox WHERE id = :key FOR UPDATE"), {"key": keys[1]}
        )
        assert executor.submit(outbox.drain, task_id).result(timeout=5) == 10
        assert set(store.objects) == {keys[0], keys[1], keys[12]}
    assert outbox.drain() == 3
    assert store.objects == {}
