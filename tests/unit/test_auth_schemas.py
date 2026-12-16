import pytest
from pydantic import ValidationError

from src.adapters.http.auth_schemas import LoginRequest, UserCreate


@pytest.mark.parametrize("credentials", [UserCreate, LoginRequest])
def test_email_canonicalizes_local_case_without_folding_the_idna_domain(
    credentials: type[UserCreate | LoginRequest],
) -> None:
    password = "synthetic-schema-password"
    email = credentials.model_validate({"email": "  Straße@FAẞ.DE  ", "password": password}).email
    assert email == "strasse@faß.de"
    assert credentials.model_validate({"email": email, "password": password}).email == email


@pytest.mark.parametrize("credentials", [UserCreate, LoginRequest])
def test_email_rejects_address_that_exceeds_maximum_length_after_local_casefold(
    credentials: type[UserCreate | LoginRequest],
) -> None:
    domain = ".".join(("a" * 63,) * 3 + ("com",))
    email = f"{'İ' * 21}@{domain}"
    with pytest.raises(ValidationError, match="Invalid email address"):
        credentials.model_validate({"email": email, "password": "synthetic-schema-password"})
