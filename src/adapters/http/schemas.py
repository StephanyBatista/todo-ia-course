import re
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from src.domain.title import MAX_TITLE_LENGTH

Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE_LENGTH)
]


_EXTENDED_DATETIME_PREFIX = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt]")
_BASIC_DATETIME = re.compile(
    r"([0-9]{4})([0-9]{2})([0-9]{2})[Tt]([0-9]{2})([0-9]{2})"
    r"(?:([0-9]{2})([.,][0-9]+)?)?([Zz]|[+-][0-9]{2}:?[0-9]{2})"
)


def _require_iso_datetime(value: object) -> str:
    # AwareDatetime alone also accepts numeric timestamps, even as strings.
    if isinstance(value, str):
        if _EXTENDED_DATETIME_PREFIX.match(value):
            return value
        if match := _BASIC_DATETIME.fullmatch(value):
            year, month, day, hour, minute, second, fraction, offset = match.groups()
            return f"{year}-{month}-{day}T{hour}:{minute}:{second or '00'}{fraction or ''}{offset}"
    raise ValueError("A deadline must be an ISO 8601 date and time with an explicit offset.")


def _deadline_in_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("The deadline is out of range in UTC.") from None


Deadline = Annotated[
    AwareDatetime, BeforeValidator(_require_iso_datetime), AfterValidator(_deadline_in_utc)
]


class StepCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    steps: list[StepCreate] = Field(default_factory=list)
    due_at: Deadline | None = None


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"minProperties": 1})

    title: Title | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    completed: StrictBool | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    due_at: Deadline | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        for field in self.model_fields_set:
            if field != "due_at" and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null.")
        return self


class StepUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed: StrictBool


class StepResponse(BaseModel):
    id: UUID
    title: str
    completed: bool


class TaskResponse(BaseModel):
    id: UUID
    title: str
    completed: bool
    steps: list[StepResponse]
    due_at: datetime | None
