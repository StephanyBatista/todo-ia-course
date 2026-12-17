from dataclasses import dataclass
from unicodedata import category
from uuid import UUID

MAX_ATTACHMENTS_PER_TASK = 10
MAX_ATTACHMENT_SIZE = 10_000_000
MAX_ATTACHMENT_NAME_LENGTH = 255


class InvalidAttachmentError(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid attachment input.")


class AttachmentSizeLimitError(ValueError):
    def __init__(self) -> None:
        super().__init__(f"An attachment cannot exceed {MAX_ATTACHMENT_SIZE} bytes.")


class AttachmentCountLimitError(ValueError):
    def __init__(self) -> None:
        super().__init__(f"A task cannot have more than {MAX_ATTACHMENTS_PER_TASK} attachments.")


@dataclass(frozen=True, slots=True)
class Attachment:
    id: UUID
    name: str
    size: int

    def __post_init__(self) -> None:
        if (
            not 1 <= len(self.name) <= MAX_ATTACHMENT_NAME_LENGTH
            or self.name in {".", ".."}
            or any(character in "/\\" or category(character) == "Cc" for character in self.name)
            or self.size < 0
        ):
            raise InvalidAttachmentError()
        if self.size > MAX_ATTACHMENT_SIZE:
            raise AttachmentSizeLimitError()
