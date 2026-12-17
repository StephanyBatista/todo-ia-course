from contextlib import AbstractContextManager
from typing import Protocol
from uuid import UUID

from src.domain.attachment import Attachment


class AttachmentRepository(Protocol):
    """Access one owner's tasks; raise TaskNotFoundError for missing tasks or attachment pairs."""

    def list_all(self, task_id: UUID) -> list[Attachment]: ...

    def get(self, task_id: UUID, attachment_id: UUID) -> Attachment: ...

    def delete(self, task_id: UUID, attachment_id: UUID) -> None:
        """Revoke access and record object deletion in the same transaction."""
        ...

    def publication(self, task_id: UUID, items: list[Attachment]) -> AbstractContextManager[None]:
        """Check access and capacity and reserve cleanup before any PUT.

        On normal exit, recheck access and capacity and publish all items atomically.
        On failure, leave the reservations for cleanup.
        """
        ...
