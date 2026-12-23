from collections.abc import Callable
from time import time
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, text

AccountFactory = Callable[[TestClient, str], tuple[UUID, dict[str, str]]]


def assert_bearer_challenge(response: Response) -> None:
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/tasks", None),
        ("POST", "/tasks", {"title": "Ler"}),
        ("GET", "/tasks/{task_id}", None),
        ("PATCH", "/tasks/{task_id}", {"title": "Reler"}),
        ("DELETE", "/tasks/{task_id}", None),
        ("PATCH", "/tasks/{task_id}/steps/{step_id}", {"completed": True}),
    ],
)
def test_all_task_operations_require_bearer_authentication(
    anonymous_client: TestClient, method: str, path: str, payload: dict[str, object] | None
) -> None:
    response = anonymous_client.request(
        method, path.format(task_id=uuid4(), step_id=uuid4()), json=payload
    )
    assert_bearer_challenge(response)


@pytest.mark.parametrize("invalid", ["signature", "expiry"])
def test_invalid_jwt_returns_the_same_bearer_challenge_as_missing_token(
    anonymous_client: TestClient, account_factory: AccountFactory, jwt_secret: str, invalid: str
) -> None:
    user_id, _ = account_factory(anonymous_client, "jwt@example.com")
    now = int(time())
    expires_at = now - 60 if invalid == "expiry" else now + 1800
    key = b"\x00" * 32 if invalid == "signature" else bytes.fromhex(jwt_secret)
    token = jwt.encode(
        {
            "sub": str(user_id),
            "iat": expires_at - 1800,
            "exp": expires_at,
            "iss": "todo-list-api",
            "aud": "todo-list-api",
        },
        key,
        algorithm="HS256",
    )
    response = anonymous_client.get("/tasks", headers={"Authorization": f"Bearer {token}"})
    assert_bearer_challenge(response)
    assert response.json() == anonymous_client.get("/tasks").json()


def test_token_for_removed_account_returns_the_same_bearer_challenge_as_missing_token(
    anonymous_client: TestClient, account_factory: AccountFactory, database_engine: Engine
) -> None:
    user_id, headers = account_factory(anonymous_client, "removed@example.com")
    assert anonymous_client.get("/tasks", headers=headers).status_code == 200
    with database_engine.begin() as connection:
        deleted = connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        assert deleted.rowcount == 1

    response = anonymous_client.get("/tasks", headers=headers)
    assert_bearer_challenge(response)
    assert response.json() == anonymous_client.get("/tasks").json()


@pytest.mark.parametrize("invalid", ["scheme", "empty", "duplicate", "combined"])
def test_authorization_requires_a_single_bearer_credential(
    anonymous_client: TestClient, account_factory: AccountFactory, invalid: str
) -> None:
    _, headers = account_factory(anonymous_client, "headers@example.com")
    authorization = headers["Authorization"]
    invalid_headers = {
        "scheme": [("Authorization", authorization.replace("Bearer ", "Basic ", 1))],
        "empty": [("Authorization", "Bearer")],
        "duplicate": [("Authorization", authorization), ("authorization", authorization)],
        "combined": [("Authorization", f"{authorization}, {authorization}")],
    }
    response = anonymous_client.get("/tasks", headers=invalid_headers[invalid])
    assert_bearer_challenge(response)
    assert response.json() == anonymous_client.get("/tasks").json()


def test_bearer_scheme_is_case_insensitive(
    anonymous_client: TestClient, account_factory: AccountFactory
) -> None:
    _, headers = account_factory(anonymous_client, "case@example.com")
    response = anonymous_client.get(
        "/tasks",
        headers={"Authorization": headers["Authorization"].replace("Bearer ", "bEaReR ", 1)},
    )
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    "body", [b'{"title":', b'{"title":"\xff"}'], ids=["truncated", "invalid-utf8"]
)
def test_authentication_precedes_decoding_malformed_task_json(
    anonymous_client: TestClient, account_factory: AccountFactory, body: bytes
) -> None:
    json_headers = {"Content-Type": "application/json"}
    unauthenticated = anonymous_client.post("/tasks", content=body, headers=json_headers)
    assert_bearer_challenge(unauthenticated)

    _, headers = account_factory(anonymous_client, "malformed@example.com")
    authenticated = anonymous_client.post(
        "/tasks", content=body, headers={**json_headers, **headers}
    )
    assert authenticated.status_code == 422


def test_accounts_can_only_create_read_update_and_delete_their_own_tasks(
    anonymous_client: TestClient, account_factory: AccountFactory, database_engine: Engine
) -> None:
    owner_a, headers_a = account_factory(anonymous_client, "owner-a@example.com")
    owner_b, headers_b = account_factory(anonymous_client, "owner-b@example.com")
    created_a = anonymous_client.post(
        "/tasks",
        json={"title": "Ler", "steps": [{"title": "Escolher"}], "due_at": "2026-07-20T18:00:00Z"},
        headers=headers_a,
    )
    assert created_a.status_code == 201
    empty_b = anonymous_client.get("/tasks", headers=headers_b)
    assert empty_b.status_code == 200 and empty_b.json() == []
    created_b = anonymous_client.post("/tasks", json={"title": "Escrever"}, headers=headers_b)
    assert created_b.status_code == 201
    task_a, task_b = created_a.json(), created_b.json()
    path_a = created_a.headers["location"]
    assert "owner_id" not in task_a and "owner_id" not in task_b
    with database_engine.connect() as connection:
        owners_by_task = dict(connection.execute(text("SELECT id, owner_id FROM tasks")).all())
    assert owners_by_task == {UUID(task_a["id"]): owner_a, UUID(task_b["id"]): owner_b}

    list_a = anonymous_client.get("/tasks", headers=headers_a).json()
    list_b = anonymous_client.get("/tasks", headers=headers_b).json()
    assert list_a == [task_a] and list_b == [task_b]

    step_suffix = f"/steps/{task_a['steps'][0]['id']}"
    missing_id = str(uuid4())
    for method, suffix, payload in [
        ("GET", "", None),
        ("PATCH", "", {"title": "Alteração alheia", "due_at": None}),
        ("DELETE", "", None),
        ("PATCH", step_suffix, {"completed": True}),
    ]:
        foreign = anonymous_client.request(method, path_a + suffix, json=payload, headers=headers_b)
        missing = anonymous_client.request(
            method, f"/tasks/{missing_id}{suffix}", json=payload, headers=headers_b
        )
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json() == {
            "detail": missing.json()["detail"].replace(missing_id, task_a["id"])
        }

    assigned_to_other_owner = anonymous_client.post(
        "/tasks", json={"title": "Não salvar", "owner_id": str(owner_a)}, headers=headers_b
    )
    assert assigned_to_other_owner.status_code == 422
    assert anonymous_client.get("/tasks", headers=headers_a).json() == [task_a]
    assert anonymous_client.get("/tasks", headers=headers_b).json() == [task_b]
    assert anonymous_client.get(path_a, headers=headers_a).json() == task_a

    completed = anonymous_client.patch(
        path_a + step_suffix, json={"completed": True}, headers=headers_a
    )
    assert completed.status_code == 200
    assert completed.json() == {
        **task_a,
        "completed": True,
        "steps": [{**task_a["steps"][0], "completed": True}],
    }
    assert anonymous_client.delete(path_a, headers=headers_a).status_code == 204
    assert anonymous_client.get("/tasks", headers=headers_a).json() == []
    assert anonymous_client.get("/tasks", headers=headers_b).json() == [task_b]


def test_authenticated_patch_validates_body_before_looking_up_foreign_or_missing_task(
    anonymous_client: TestClient, account_factory: AccountFactory
) -> None:
    _, headers_a = account_factory(anonymous_client, "patch-a@example.com")
    _, headers_b = account_factory(anonymous_client, "patch-b@example.com")
    created = anonymous_client.post(
        "/tasks", json={"title": "Ler", "steps": [{"title": "Escolher"}]}, headers=headers_a
    )
    assert created.status_code == 201
    path_a = created.headers["location"]
    step_suffix = f"/steps/{created.json()['steps'][0]['id']}"
    for path in (path_a, f"/tasks/{uuid4()}"):
        for suffix in ("", step_suffix):
            response = anonymous_client.patch(
                path + suffix, json={"completed": "true"}, headers=headers_b
            )
            assert response.status_code == 422
