from dataclasses import dataclass
from uuid import UUID

from src.domain.title import normalize_title


@dataclass(frozen=True, slots=True)
class Step:
    id: UUID
    title: str
    completed: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", normalize_title(self.title))
