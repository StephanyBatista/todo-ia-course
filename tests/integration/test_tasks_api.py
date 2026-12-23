from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from src.adapters.http.app import create_app
from src.adapters.storage.s3 import S3ObjectStore


def test_crud_endpoints(client: TestClient) -> None:
    empty = client.get("/tasks")
    assert empty.status_code == 200
    assert empty.json() == []

    created = client.post("/tasks", json={"title": "  Comprar pão  "})
    assert created.status_code == 201
    task = created.json()
    assert task == {
        "id": str(UUID(task["id"])),
        "title": "Comprar pão",
        "completed": False,
        "steps": [],
        "due_at": None,
    }
    path = created.headers["location"]
    assert path == f"/tasks/{task['id']}"

    listed = client.get("/tasks")
    assert listed.status_code == 200
    assert listed.json() == [task]

    fetched = client.get(path)
    assert fetched.status_code == 200
    assert fetched.json() == task

    updated = client.patch(path, json={"completed": True})
    assert updated.status_code == 200
    task["completed"] = True
    assert updated.json() == task
    assert client.get(path).json() == task

    deleted = client.delete(path)
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get(path).status_code == 404
    assert client.get("/tasks").json() == []


def test_due_at_lifecycle(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Ler", "due_at": "2026-07-20T15:00:00-03:00"})
    assert created.status_code == 201
    assert created.json()["due_at"] == "2026-07-20T18:00:00Z"
    path = created.headers["location"]
    still_dated = client.post(
        "/tasks", json={"title": "Revisar", "due_at": "2026-07-20T19:00:00Z"}
    ).json()
    undated = client.post("/tasks", json={"title": "Guardar", "due_at": None}).json()
    assert undated["due_at"] is None
    assert client.get("/tasks").json() == [created.json(), still_dated, undated]

    renamed = client.patch(path, json={"title": "Reler"})
    assert renamed.json()["due_at"] == "2026-07-20T18:00:00Z"
    completed = client.patch(path, json={"completed": True})
    assert completed.json() == {**renamed.json(), "completed": True}
    assert client.get("/tasks").json() == [still_dated, undated, completed.json()]

    reopened = client.patch(path, json={"completed": False, "due_at": "2001-07-20T23:30:00-03:00"})
    assert reopened.json() == {**renamed.json(), "due_at": "2001-07-21T02:30:00Z"}
    assert client.get("/tasks").json() == [reopened.json(), still_dated, undated]

    cleared = client.patch(path, json={"due_at": None})
    assert cleared.status_code == 200
    assert cleared.json() == {**reopened.json(), "due_at": None}
    assert client.get(path).json() == cleared.json()
    expected = [still_dated, *sorted([cleared.json(), undated], key=lambda task: task["id"])]
    assert client.get("/tasks").json() == expected
    assert client.get("/tasks").json() == expected


@pytest.mark.parametrize(
    "due_at",
    [
        "2026-07-20",
        "2026-07-20T15:00:00",
        "2026-02-30T15:00:00Z",
        1234567890,
        "1234567890",
        "0001-01-01T00:00:00+02:00",
    ],
)
def test_invalid_due_at(client: TestClient, due_at: str | int) -> None:
    created = client.post("/tasks", json={"title": "Ler"})
    path = created.headers["location"]
    for response in (
        client.post("/tasks", json={"title": "Não salvar", "due_at": due_at}),
        client.patch(path, json={"title": "Não salvar", "due_at": due_at}),
    ):
        assert response.status_code == 422
        assert str(due_at) not in response.text
    assert client.get("/tasks").json() == [created.json()]


def test_create_and_update_accept_basic_iso_deadlines(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Ler", "due_at": "20260720T150000-0300"})
    assert created.status_code == 201
    assert created.json()["due_at"] == "2026-07-20T18:00:00Z"

    updated = client.patch(created.headers["location"], json={"due_at": "20260720T163015.123Z"})
    assert updated.status_code == 200
    assert updated.json()["due_at"] == "2026-07-20T16:30:15.123000Z"


def test_patch_validation_does_not_echo_a_valid_due_at(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Ler"})
    path = created.headers["location"]
    deadline = "2026-07-20T18:00:00Z"
    response = client.patch(path, json={"completed": None, "due_at": deadline})
    assert response.status_code == 422
    assert deadline not in response.text
    assert response.json()["detail"][0]["loc"] == ["body"]
    assert client.get(path).json() == created.json()


def test_validation_retains_known_field_location_but_not_arbitrary_keys(client: TestClient) -> None:
    deadline = "2026-07-20T18:00:00Z"
    response = client.post("/tasks", json={"title": "", "due_at": deadline, deadline: None})
    assert response.status_code == 422
    assert deadline not in response.text
    errors = response.json()["detail"]
    assert {error["type"] for error in errors} == {"string_too_short", "extra_forbidden"}
    assert ["body", "title"] in [error["loc"] for error in errors]
    assert all(error.keys() == {"loc", "type", "msg"} for error in errors)


def test_task_and_step_titles_with_nul_survive_create_and_rename(client: TestClient) -> None:
    task_title, step_title = "Café\x00🥐", "Escolher\x00pão"
    created = client.post("/tasks", json={"title": task_title, "steps": [{"title": step_title}]})
    assert created.status_code == 201
    task = created.json()
    path = created.headers["location"]
    assert task["title"] == task_title
    assert task["steps"][0]["title"] == step_title
    fetched = client.get(path)
    assert fetched.status_code == 200
    assert fetched.json() == task

    new_title = "\x00" + "選" * 199
    renamed = client.patch(path, json={"title": new_title})
    assert renamed.status_code == 200
    task["title"] = new_title
    assert renamed.json() == task
    fetched = client.get(path)
    assert fetched.status_code == 200
    assert fetched.json() == task


def test_environment_can_configure_postgresql(
    database_url: str,
    jwt_secret: str,
    object_store: S3ObjectStore,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TODO_DATABASE_URL", database_url)
    with TestClient(create_app(jwt_secret=jwt_secret, object_store=object_store)) as client:
        _, headers = account_factory(client, "environment@example.com")
        client.headers.update(headers)
        response = client.post("/tasks", json={"title": "Ler"})
        assert response.status_code == 201
        assert client.get("/tasks").json() == [response.json()]


def test_changes_survive_app_restart(
    database_url: str,
    jwt_secret: str,
    object_store: S3ObjectStore,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
) -> None:
    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as client:
        _, headers = account_factory(client, "restart@example.com")
        client.headers.update(headers)
        created = client.post("/tasks", json={"title": "Antes"})
        assert created.status_code == 201
        path = created.headers["location"]
        updated = client.patch(
            path, json={"title": "Depois", "completed": True, "due_at": "2026-07-20T18:00:00Z"}
        )
        assert updated.status_code == 200

    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as client:
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.json() == {
            "id": created.json()["id"],
            "title": "Depois",
            "completed": True,
            "steps": [],
            "due_at": "2026-07-20T18:00:00Z",
        }


def test_step_completion_and_reopening_are_persisted(
    database_url: str,
    jwt_secret: str,
    object_store: S3ObjectStore,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
) -> None:
    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as client:
        _, headers = account_factory(client, "steps@example.com")
        client.headers.update(headers)
        created = client.post(
            "/tasks", json={"title": "Ler", "steps": [{"title": "  Escolher  "}, {"title": "Ler"}]}
        )
        assert created.status_code == 201
        task = created.json()
        path = created.headers["location"]
        first, second = task["steps"]
        assert task["completed"] is False
        assert first == {"id": str(UUID(first["id"])), "title": "Escolher", "completed": False}
        assert second == {"id": str(UUID(second["id"])), "title": "Ler", "completed": False}
        assert first["id"] != second["id"]
        assert client.get("/tasks").json() == [task]

        first_path, second_path = (f"{path}/steps/{step['id']}" for step in (first, second))
        partial = client.patch(second_path, json={"completed": True})
        assert partial.status_code == 200
        second["completed"] = True
        assert partial.json() == task
        assert client.get(path).json() == task

        finished = client.patch(first_path, json={"completed": True})
        assert finished.status_code == 200
        first["completed"] = task["completed"] = True
        assert finished.json() == task

    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as client:
        client.headers.update(headers)
        assert client.get(path).json() == task
        reopened = client.patch(second_path, json={"completed": False})
        assert reopened.status_code == 200
        second["completed"] = task["completed"] = False
        assert reopened.json() == task
        assert client.get(path).json() == task


def test_simultaneous_updates_to_different_steps_are_not_lost(client: TestClient) -> None:
    created = client.post(
        "/tasks", json={"title": "Ler", "steps": [{"title": "Escolher"}, {"title": "Ler"}]}
    )
    path = created.headers["location"]
    step_ids = [step["id"] for step in created.json()["steps"]]
    barrier = Barrier(len(step_ids), timeout=5)

    def complete(step_id: str) -> int:
        barrier.wait()
        return client.patch(f"{path}/steps/{step_id}", json={"completed": True}).status_code

    with ThreadPoolExecutor(max_workers=len(step_ids)) as executor:
        assert list(executor.map(complete, step_ids)) == [200, 200]

    task = client.get(path).json()
    assert task["completed"] is True
    assert all(step["completed"] for step in task["steps"])


def test_task_with_steps_rejects_manual_completion_but_can_be_renamed(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Ler", "steps": [{"title": "Escolher"}]})
    path = created.headers["location"]

    deadline = "2026-07-20T18:00:00Z"
    scheduled = client.patch(path, json={"due_at": deadline})
    assert scheduled.status_code == 200
    assert scheduled.json() == {**created.json(), "due_at": deadline}

    conflict = client.patch(path, json={"title": "Não salvar", "completed": True, "due_at": None})
    assert conflict.status_code == 409
    assert client.get(path).json() == scheduled.json()

    renamed = client.patch(path, json={"title": "Reler"})
    assert renamed.status_code == 200
    assert renamed.json() == {**scheduled.json(), "title": "Reler"}


def test_step_update_returns_404_if_task_or_its_step_does_not_exist(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Ler", "steps": [{"title": "Escolher"}]})
    other = client.post("/tasks", json={"title": "Outra", "steps": [{"title": "Preparar"}]})
    task_path = created.headers["location"]
    missing_task, missing_step = uuid4(), uuid4()
    foreign_step = other.json()["steps"][0]["id"]
    attempts = [
        (f"/tasks/{missing_task}/steps/{foreign_step}", str(missing_task)),
        (f"{task_path}/steps/{missing_step}", str(missing_step)),
        (f"{task_path}/steps/{foreign_step}", foreign_step),
    ]
    for path, missing_id in attempts:
        response = client.patch(path, json={"completed": True})
        assert response.status_code == 404
        assert missing_id in response.json()["detail"]
    assert client.get(task_path).json() == created.json()
    assert client.get(other.headers["location"]).json() == other.json()


def test_deleting_task_also_deletes_its_steps(client: TestClient, database_engine: Engine) -> None:
    created = client.post("/tasks", json={"title": "Ler", "steps": [{"title": "Escolher"}]})
    other = client.post("/tasks", json={"title": "Outra", "steps": [{"title": "Preparar"}]})

    assert client.delete(created.headers["location"]).status_code == 204
    assert client.get(other.headers["location"]).json() == other.json()
    with database_engine.connect() as connection:
        task_ids = connection.exec_driver_sql("SELECT task_id FROM task_steps").scalars().all()
    assert task_ids == [UUID(other.json()["id"])]


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
def test_missing_task_returns_404(client: TestClient, method: str) -> None:
    missing_id = uuid4()
    payload = {"completed": True} if method == "PATCH" else None
    response = client.request(method, f"/tasks/{missing_id}", json=payload)

    assert response.status_code == 404
    assert str(missing_id) in response.json()["detail"]


def test_invalid_uuid_returns_422(client: TestClient) -> None:
    response = client.get("/tasks/not-a-uuid")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["path", "task_id"]
    assert "not-a-uuid" not in response.text


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"title": " "},
        {"title": "x" * 201},
        {"title": None},
        {"title": "Ler", "id": "extra"},
        {"title": "Ler", "steps": None},
        {"title": "Ler", "steps": ["Escolher"]},
        {"title": "Ler", "steps": [{"title": " "}]},
        {"title": "Ler", "steps": [{"title": "x" * 201}]},
        {"title": "Ler", "steps": [{"title": "Escolher", "completed": True}]},
    ],
)
def test_create_rejects_invalid_payload(client: TestClient, payload: dict[str, object]) -> None:
    assert client.post("/tasks", json=payload).status_code == 422
    assert client.get("/tasks").json() == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"title": None},
        {"title": " "},
        {"completed": None},
        {"completed": "true"},
        {"unknown": 1},
    ],
)
def test_update_rejects_invalid_payload(client: TestClient, payload: dict[str, object]) -> None:
    created = client.post("/tasks", json={"title": "Ler"})
    path = created.headers["location"]

    assert client.patch(path, json=payload).status_code == 422
    assert client.get(path).json() == created.json()


@pytest.mark.parametrize(
    "payload",
    [{}, {"completed": None}, {"completed": "true"}, {"completed": True, "title": "Outro"}],
)
def test_step_update_rejects_invalid_payload(
    client: TestClient, payload: dict[str, object]
) -> None:
    created = client.post("/tasks", json={"title": "Ler", "steps": [{"title": "Escolher"}]})
    path = created.headers["location"]
    step_id = created.json()["steps"][0]["id"]

    assert client.patch(f"{path}/steps/{step_id}", json=payload).status_code == 422
    assert client.get(path).json() == created.json()
