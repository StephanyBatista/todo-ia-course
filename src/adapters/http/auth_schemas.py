from typing import Annotated, Literal
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class _Credentials(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    email: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, email: str) -> str:
        try:
            return validate_email(email.strip(), check_deliverability=False).normalized.casefold()
        except EmailNotValidError:
            raise ValueError("Invalid email address.") from None


class UserCreate(_Credentials):
    password: Annotated[SecretStr, Field(min_length=15, max_length=128)]


class LoginRequest(_Credentials):
    password: Annotated[SecretStr, Field(min_length=1, max_length=128)]


class UserResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    id: UUID
    email: str


class LoginResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    access_token: str
    token_type: Literal["bearer"] = "bearer"
