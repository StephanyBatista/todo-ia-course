from dataclasses import dataclass
from typing import BinaryIO, Protocol
from uuid import UUID, uuid4

from src.domain.attachment import (
    MAX_ATTACHMENTS_PER_TASK,
    Attachment,
    AttachmentCountLimitError,
    InvalidAttachmentError,
)
from src.services.attachment_repository import AttachmentRepository


class AttachmentStorageError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Attachment storage is unavailable.")


class ObjectStore(Protocol):
    """Store objects by opaque UUID, raising AttachmentStorageError on storage failure."""

    def put(self, key: UUID, stream: BinaryIO) -> None: ...

    def get(self, key: UUID) -> bytes: ...

    def delete(self, key: UUID) -> None:
        """Remove an object idempotently."""
        ...


@dataclass(frozen=True, slots=True)
class Upload:
    """An upload stream whose size has already been measured in bytes."""

    name: str
    size: int
    stream: BinaryIO


class AttachmentService:
    def __init__(self, repository: AttachmentRepository, store: ObjectStore) -> None:
        self.repository = repository
        self.store = store

    def upload(self, task_id: UUID, files: list[Upload]) -> list[Attachment]:
        if not files:
            raise InvalidAttachmentError()
        if len(files) > MAX_ATTACHMENTS_PER_TASK:
            raise AttachmentCountLimitError()
        items = [Attachment(id=uuid4(), name=file.name, size=file.size) for file in files]
        with self.repository.publication(task_id, items):
            for item, file in zip(items, files, strict=True):
                self.store.put(item.id, file.stream)
        return items

    def list_all(self, task_id: UUID) -> list[Attachment]:
        return self.repository.list_all(task_id)

    def download(self, task_id: UUID, attachment_id: UUID) -> tuple[Attachment, bytes]:
        attachment = self.repository.get(task_id, attachment_id)
        return attachment, self.store.get(attachment.id)

    def delete(self, task_id: UUID, attachment_id: UUID) -> None:
        self.repository.delete(task_id, attachment_id)
