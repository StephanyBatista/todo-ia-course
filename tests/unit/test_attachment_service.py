from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from typing import BinaryIO
from uuid import UUID, uuid4

import pytest

from src.domain.attachment import (
    Attachment,
    AttachmentCountLimitError,
    AttachmentSizeLimitError,
    InvalidAttachmentError,
)
from src.services.attachment_service import AttachmentService, AttachmentStorageError, Upload
from src.services.task_service import TaskNotFoundError


class InMemoryAttachmentRepository:
    def __init__(self) -> None:
        self.owned_tasks = {uuid4(), uuid4()}
        self.visible: list[tuple[UUID, Attachment]] = []
        self.reservations: list[UUID] = []

    def list_all(self, task_id: UUID) -> list[Attachment]:
        if task_id not in self.owned_tasks:
            raise TaskNotFoundError(task_id)
        return [attachment for owner_task, attachment in self.visible if owner_task == task_id]

    def get(self, task_id: UUID, attachment_id: UUID) -> Attachment:
        for attachment in self.list_all(task_id):
            if attachment.id == attachment_id:
                return attachment
        raise TaskNotFoundError(task_id)

    def delete(self, task_id: UUID, attachment_id: UUID) -> None:
        self.visible.remove((task_id, self.get(task_id, attachment_id)))

    @contextmanager
    def publication(self, task_id: UUID, items: list[Attachment]) -> Iterator[None]:
        if len(self.list_all(task_id)) + len(items) > 10:
            raise AttachmentCountLimitError()
        self.reservations.extend(item.id for item in items)
        yield
        self.visible.extend((task_id, item) for item in items)
        for item in items:
            self.reservations.remove(item.id)


class InMemoryObjectStore:
    def __init__(self) -> None:
        self.objects: dict[UUID, bytes] = {}
        self.calls: list[tuple[str, UUID]] = []
        self.fail_put_for: bytes | None = None
        self.fail_get = False

    def put(self, key: UUID, stream: BinaryIO) -> None:
        self.calls.append(("put", key))
        data = stream.read()
        if self.fail_put_for == data:
            raise AttachmentStorageError()
        self.objects[key] = data

    def get(self, key: UUID) -> bytes:
        self.calls.append(("get", key))
        if self.fail_get:
            raise AttachmentStorageError()
        return self.objects[key]

    def delete(self, key: UUID) -> None:
        self.calls.append(("delete", key))
        self.objects.pop(key, None)


@pytest.fixture
def repository() -> InMemoryAttachmentRepository:
    return InMemoryAttachmentRepository()


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def service(
    repository: InMemoryAttachmentRepository, store: InMemoryObjectStore
) -> AttachmentService:
    return AttachmentService(repository, store)


@pytest.fixture
def task_id(repository: InMemoryAttachmentRepository) -> UUID:
    return next(iter(repository.owned_tasks))


def upload(name: str = "proof.bin", data: bytes = b"\x00\xff") -> Upload:
    return Upload(name=name, size=len(data), stream=BytesIO(data))


def test_duplicate_uploads(service: AttachmentService, task_id: UUID) -> None:
    first, second = service.upload(task_id, [upload(), upload()])

    assert first.id != second.id
    assert first.name == second.name == "proof.bin"
    assert first.size == second.size == 2
    assert service.download(task_id, first.id) == (first, b"\x00\xff")
    assert service.download(task_id, second.id) == (second, b"\x00\xff")
    assert set(service.list_all(task_id)) == {first, second}


def test_upload_returns_metadata_in_input_order(service: AttachmentService, task_id: UUID) -> None:
    items = service.upload(task_id, [upload("z.pdf", b"pdf"), upload("é" * 255, b"")])

    assert [(item.name, item.size) for item in items] == [("z.pdf", 3), ("é" * 255, 0)]
    assert service.download(task_id, items[0].id) == (items[0], b"pdf")
    assert service.download(task_id, items[1].id) == (items[1], b"")


def test_limits(
    service: AttachmentService,
    repository: InMemoryAttachmentRepository,
    store: InMemoryObjectStore,
    task_id: UUID,
) -> None:
    assert service.list_all(task_id) == []
    with pytest.raises(AttachmentCountLimitError):
        service.upload(uuid4(), [upload() for _ in range(11)])
    with pytest.raises(AttachmentSizeLimitError):
        service.upload(task_id, [upload(), upload(data=b"x" * 10_000_001)])
    assert store.calls == []
    assert repository.reservations == []

    items = service.upload(task_id, [upload(data=b"x" * 10_000_000), *[upload() for _ in range(9)]])
    assert len(items) == 10
    assert items[0].size == 10_000_000
    assert len(store.objects[items[0].id]) == 10_000_000
    assert store.calls == [("put", item.id) for item in items]
    assert repository.reservations == []

    with pytest.raises(AttachmentCountLimitError):
        service.upload(task_id, [upload()])
    assert store.calls == [("put", item.id) for item in items]
    assert set(service.list_all(task_id)) == set(items)


@pytest.mark.parametrize(
    "name", ["", ".", "..", "a\x00b", "a\rb", "a\nb", "a\x7fb", "a\x85b", "a/b", "a\\b", "é" * 256]
)
def test_invalid_name(
    service: AttachmentService,
    repository: InMemoryAttachmentRepository,
    store: InMemoryObjectStore,
    task_id: UUID,
    name: str,
) -> None:
    with pytest.raises(InvalidAttachmentError):
        service.upload(task_id, [upload(), upload(name)])

    assert store.calls == []
    assert repository.reservations == []
    assert service.list_all(task_id) == []


def test_empty_upload_is_invalid(service: AttachmentService, store: InMemoryObjectStore) -> None:
    with pytest.raises(InvalidAttachmentError):
        service.upload(uuid4(), [])

    assert store.calls == []


def test_negative_size_is_invalid(
    service: AttachmentService, store: InMemoryObjectStore, task_id: UUID
) -> None:
    with pytest.raises(InvalidAttachmentError):
        service.upload(task_id, [Upload(name="proof.bin", size=-1, stream=BytesIO())])

    assert store.calls == []


def test_wrong_task(
    service: AttachmentService,
    repository: InMemoryAttachmentRepository,
    store: InMemoryObjectStore,
    task_id: UUID,
) -> None:
    (attachment,) = service.upload(task_id, [upload()])
    store.calls.clear()
    other_task_id = next(iter(repository.owned_tasks - {task_id}))
    missing_task_id = uuid4()

    assert service.list_all(other_task_id) == []
    with pytest.raises(TaskNotFoundError):
        service.upload(missing_task_id, [upload()])
    with pytest.raises(TaskNotFoundError):
        service.list_all(missing_task_id)
    with pytest.raises(TaskNotFoundError) as download:
        service.download(other_task_id, attachment.id)
    with pytest.raises(TaskNotFoundError) as delete:
        service.delete(other_task_id, attachment.id)
    assert str(download.value) == str(delete.value) == str(TaskNotFoundError(other_task_id))
    assert store.calls == []
    assert service.list_all(task_id) == [attachment]


def test_failed_second_put(
    service: AttachmentService,
    repository: InMemoryAttachmentRepository,
    store: InMemoryObjectStore,
    task_id: UUID,
) -> None:
    store.fail_put_for = b"unavailable"

    with pytest.raises(AttachmentStorageError):
        service.upload(task_id, [upload(data=b"stored"), upload(data=b"unavailable")])

    assert repository.visible == []
    assert len(repository.reservations) == 2
    first, second = repository.reservations
    assert first != second
    assert store.calls == [("put", first), ("put", second)]
    assert store.objects == {first: b"stored"}


def test_failed_get_leaves_attachment_visible(
    service: AttachmentService, store: InMemoryObjectStore, task_id: UUID
) -> None:
    (attachment,) = service.upload(task_id, [upload()])
    store.fail_get = True

    with pytest.raises(AttachmentStorageError):
        service.download(task_id, attachment.id)

    assert service.list_all(task_id) == [attachment]


def test_delete(service: AttachmentService, store: InMemoryObjectStore, task_id: UUID) -> None:
    (attachment,) = service.upload(task_id, [upload()])
    store.calls.clear()

    service.delete(task_id, attachment.id)

    assert service.list_all(task_id) == []
    with pytest.raises(TaskNotFoundError) as delete:
        service.delete(task_id, attachment.id)
    assert str(delete.value) == str(TaskNotFoundError(task_id))
    with pytest.raises(TaskNotFoundError):
        service.download(task_id, attachment.id)
    assert store.calls == []
    assert store.objects == {attachment.id: b"\x00\xff"}
