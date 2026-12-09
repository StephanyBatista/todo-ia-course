from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator
from pydantic.json_schema import SkipJsonSchema

from src.domain.title import MAX_TITLE_LENGTH

Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE_LENGTH)
]


class StepCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    steps: list[StepCreate] = Field(default_factory=list)


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"minProperties": 1})

    title: Title | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    completed: StrictBool | SkipJsonSchema[None] = Field(default_factory=lambda: None)

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        for field in self.model_fields_set:
            if getattr(self, field) is None:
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
