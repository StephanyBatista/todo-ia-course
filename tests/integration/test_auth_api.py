from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

EMAIL = "pessoa@example.com"
PASSWORD = "synthetic-credential-marker"
INVALID_PAYLOAD = {"detail": "Invalid credentials payload."}


def test_register_normalizes_email_and_persists_only_argon2id_hash(
    anonymous_client: TestClient, database_engine: Engine
) -> None:
    response = anonymous_client.post(
        "/users", json={"email": "  Pessoa@Example.com  ", "password": PASSWORD}
    )
    assert response.status_code == 201
    data = response.json()
    assert response.json() == {"id": str(UUID(data["id"])), "email": "pessoa@example.com"}

    with database_engine.connect() as connection:
        stored_email, stored_hash = connection.execute(
            text("SELECT email, password_hash FROM users WHERE id = :id"), {"id": UUID(data["id"])}
        ).one()
    assert stored_email == "pessoa@example.com"
    assert stored_hash.startswith("$argon2id$") and stored_hash != PASSWORD


def test_login_normalizes_email_and_returns_a_signed_bearer_token_without_caching(
    anonymous_client: TestClient, jwt_secret: str
) -> None:
    created = anonymous_client.post("/users", json={"email": EMAIL, "password": PASSWORD})
    assert created.status_code == 201

    response = anonymous_client.post(
        "/login", json={"email": "  PESSOA@EXAMPLE.COM  ", "password": PASSWORD}
    )
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"access_token", "token_type"}
    assert data["token_type"] == "bearer"
    assert response.headers["cache-control"] == "no-store"
    claims = jwt.decode(
        data["access_token"],
        bytes.fromhex(jwt_secret),
        algorithms=["HS256"],
        issuer="todo-list-api",
        audience="todo-list-api",
    )
    assert claims["sub"] == created.json()["id"]


def test_register_keeps_distinct_idna_domains_and_rejects_an_alias(
    anonymous_client: TestClient,
) -> None:
    international = anonymous_client.post(
        "/users", json={"email": "Pessoa@FAẞ.DE", "password": PASSWORD}
    )
    ascii_domain = anonymous_client.post(
        "/users", json={"email": "pessoa@fass.de", "password": PASSWORD}
    )
    assert [international.status_code, ascii_domain.status_code] == [201, 201]
    assert international.json()["email"] == "pessoa@faß.de"
    assert ascii_domain.json()["email"] == "pessoa@fass.de"
    assert international.json()["id"] != ascii_domain.json()["id"]

    alias = anonymous_client.post(
        "/users", json={"email": "pessoa@xn--fa-hia.de", "password": PASSWORD}
    )
    assert alias.status_code == 409


def test_login_accepts_the_returned_email_with_a_long_idna_label(
    anonymous_client: TestClient,
) -> None:
    email = f"Pessoa@{'ß' * 32}.de"
    registered = anonymous_client.post("/users", json={"email": email, "password": PASSWORD})
    assert registered.status_code == 201

    login = anonymous_client.post(
        "/login", json={"email": registered.json()["email"], "password": PASSWORD}
    )
    assert login.status_code == 200


def test_login_rejects_wrong_password_and_missing_account_identically(
    anonymous_client: TestClient,
) -> None:
    created = anonymous_client.post("/users", json={"email": EMAIL, "password": PASSWORD})
    assert created.status_code == 201

    wrong_password = anonymous_client.post("/login", json={"email": EMAIL, "password": "x"})
    missing_account = anonymous_client.post(
        "/login", json={"email": "ausente@example.com", "password": "x"}
    )
    for response in (wrong_password, missing_account):
        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid email or password."}
        assert response.headers["www-authenticate"] == "Bearer"


def test_concurrent_registration_of_same_normalized_email_creates_only_one_user(
    anonymous_client: TestClient, database_engine: Engine
) -> None:
    barrier = Barrier(2, timeout=10)

    def register(email: str) -> int:
        barrier.wait()
        return anonymous_client.post(
            "/users", json={"email": email, "password": PASSWORD}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(register, [EMAIL, "  PESSOA@EXAMPLE.COM  "]))
    assert sorted(statuses) == [201, 409]
    with database_engine.connect() as connection:
        user_count = connection.exec_driver_sql("SELECT count(*) FROM users").scalar_one()
    assert user_count == 1


@pytest.mark.parametrize("length", [15, 128])
def test_register_and_login_accept_password_at_registration_boundaries(
    anonymous_client: TestClient, length: int
) -> None:
    credentials = {"email": EMAIL, "password": "é" * length}
    assert anonymous_client.post("/users", json=credentials).status_code == 201
    assert anonymous_client.post("/login", json=credentials).status_code == 200


def test_register_rejects_password_shorter_than_15_characters(anonymous_client: TestClient) -> None:
    marker = "short-pass-123"
    response = anonymous_client.post("/users", json={"email": EMAIL, "password": marker})
    assert response.status_code == 422
    assert marker not in response.text
    assert response.json() == INVALID_PAYLOAD


@pytest.mark.parametrize("path", ["/users", "/login"])
@pytest.mark.parametrize(
    "payload",
    [
        {"email": EMAIL, "password": PASSWORD.ljust(129, "x")},
        {"email": PASSWORD, "password": PASSWORD},
        {"email": 1, "password": PASSWORD},
        {"email": EMAIL, "password": [PASSWORD]},
        {"email": EMAIL, "password": PASSWORD, "extra": PASSWORD},
    ],
    ids=[
        "password-too-long",
        "invalid-email",
        "non-string-email",
        "non-string-password",
        "extra-field",
    ],
)
def test_invalid_credentials_are_rejected_without_reflecting_input(
    anonymous_client: TestClient, path: str, payload: dict[str, object]
) -> None:
    response = anonymous_client.post(path, json=payload)
    assert response.status_code == 422
    assert PASSWORD not in response.text
    assert response.json() == INVALID_PAYLOAD


@pytest.mark.parametrize("path", ["/users", "/login"])
@pytest.mark.parametrize(
    "content",
    [
        f'{{"password":"{PASSWORD}",'.encode(),
        f'{{"email":"{EMAIL}","password":"{PASSWORD}'.encode() + b'\xff"}',
    ],
    ids=["truncated", "invalid-utf8"],
)
def test_malformed_credentials_json_is_rejected_without_reflecting_input(
    anonymous_client: TestClient, path: str, content: bytes
) -> None:
    response = anonymous_client.post(
        path, content=content, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert PASSWORD not in response.text
    assert response.json() == INVALID_PAYLOAD


def test_password_retains_surrounding_spaces(anonymous_client: TestClient) -> None:
    credentials = {"email": EMAIL, "password": f"  {PASSWORD}  "}
    assert anonymous_client.post("/users", json=credentials).status_code == 201
    assert anonymous_client.post("/login", json=credentials).status_code == 200
    assert (
        anonymous_client.post("/login", json={"email": EMAIL, "password": PASSWORD}).status_code
        == 401
    )
