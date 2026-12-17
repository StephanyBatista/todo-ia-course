from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic, sleep
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from src.adapters.http.app import create_app
from src.adapters.persistence.attachment_outbox import AttachmentOutbox
from src.adapters.storage.s3 import S3ObjectStore

AccountFactory = Callable[[TestClient, str], tuple[UUID, dict[str, str]]]
MULTIPART = {"Content-Type": "multipart/form-data; boundary=part"}
PART = b'--part\r\nContent-Disposition: form-data; name="files"; filename="private.bin"\r\n\r\n'
END = b"\r\n--part--\r\n"


def create_task(client: TestClient) -> str:
    created = client.post("/tasks", json={"title": "Pay", "steps": [{"title": "Check"}]})
    assert created.status_code == 201
    return created.headers["location"]


@pytest.fixture
def path(client: TestClient) -> str:
    return create_task(client) + "/attachments"


def attach(client: TestClient, path: str, count: int = 1) -> list[dict[str, Any]]:
    response = client.post(path, files=[("files", ("a", b"data"))] * count)
    assert response.status_code == 201
    return response.json()


def test_pdf_lifecycle(client: TestClient, path: str, s3_client: Any, bucket_name: str) -> None:
    assert client.get(path).json() == []
    payload = b"%PDF-1.7\n\x00\xff\n%%EOF"
    name = "recibo ação; 1%.pdf"
    response = client.post(path, files={"files": (name, payload, "text/html")})
    assert response.status_code == 201
    [item] = response.json()
    assert set(item) == {"id", "name", "size"}
    assert item == {"id": str(UUID(item["id"])), "name": name, "size": len(payload)}
    listed = client.get(path)
    assert listed.status_code == 200 and listed.json() == [item]
    object_key = f"attachments/{item['id']}"
    assert s3_client.get_object(Bucket=bucket_name, Key=object_key)["Body"].read() == payload

    url = path + "/" + item["id"]
    response = client.get(url)
    assert response.status_code == 200 and response.content == payload
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''recibo%20a%C3%A7%C3%A3o%3B%201%25.pdf"
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"
    deleted = client.delete(url)
    assert deleted.status_code == 204 and deleted.content == b""
    assert client.get(url).status_code == client.delete(url).status_code == 404
    assert client.get(path).json() == []
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0


def test_delete_task(client: TestClient, path: str, s3_client: Any, bucket_name: str) -> None:
    other = create_task(client) + "/attachments"
    [kept] = attach(client, other)
    response = client.post(path, files=[("files", ("b", b"")), ("files", ("a", b"x"))])
    assert response.status_code == 201
    assert [(item["name"], item["size"]) for item in response.json()] == [("b", 0), ("a", 1)]
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 3
    assert client.delete(path.removesuffix("/attachments")).status_code == 204
    assert client.get(path).status_code == 404
    [remaining] = s3_client.list_objects_v2(Bucket=bucket_name)["Contents"]
    assert remaining["Key"] == f"attachments/{kept['id']}"
    assert client.get(other + "/" + kept["id"]).content == b"data"


def forbid_storage(**kwargs: Any) -> None:
    pytest.fail("Unexpected object storage access")


def test_foreign_and_mismatched_ids(
    client: TestClient,
    path: str,
    account_factory: AccountFactory,
    s3_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [item] = attach(client, path)
    _, foreign = account_factory(client, "foreign@example.com")
    task = path.removesuffix("/attachments")
    other = create_task(client)
    missing = f"/tasks/{uuid4()}"
    with monkeypatch.context() as patch:
        for method in ("put_object", "get_object", "delete_object"):
            patch.setattr(s3_client, method, forbid_storage)
        for target, headers in ((task, foreign), (missing, {}), (other, {})):
            expected = client.get(target, headers=foreign)
            assert expected.status_code == 404
            url = target + "/attachments"
            responses = [
                client.get(url + "/" + item["id"], headers=headers),
                client.delete(url + "/" + item["id"], headers=headers),
            ]
            if target != other:
                responses.extend(
                    [
                        client.get(url, headers=headers),
                        client.post(url, files={"files": ("a", b"x")}, headers=headers),
                    ]
                )
            for response in responses:
                assert response.status_code == 404 and response.json() == expected.json()
    assert client.get(path + "/" + item["id"]).content == b"data"


def test_auth_before_body(anonymous_client: TestClient) -> None:
    def unreadable() -> Iterator[bytes]:
        pytest.fail("Read body without authentication")
        yield b""

    path = "/tasks/invalid/attachments"
    for method, url in [
        ("GET", path),
        ("POST", path),
        ("GET", path + "/bad"),
        ("DELETE", path + "/bad"),
    ]:
        response = anonymous_client.request(method, url, content=unreadable(), headers=MULTIPART)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "body",
    [
        PART + b"private\r\n" + PART + b"second" + END[:-4],
        PART.replace(b"private.bin", b"../private") + END,
        PART.replace(b"private.bin", b"C:\\private\\file") + END,
        PART.replace(b"private.bin", b"private\x00") + END,
        PART.replace(b"private.bin", b"private\r\nX-Evil: injected") + END,
        PART.replace(b"private.bin", b"private\xff") + END,
        PART.replace(b"files", b"private") + END,
        PART[:-2] + b'Content-Disposition: form-data; name="files"; filename="b"\r\n\r\n' + END,
        PART.replace(b"Content-Disposition:", b"Content-Disposition:\r\nContent-Disposition:")
        + END,
        PART.replace(b"Content-Disposition:", b"X-Other:") + END,
        PART.replace(b'"private.bin"', b'"../private"; filename="ok"') + END,
        PART.replace(b'name="files"', b'NAME = "private"; name="files"') + END,
        PART.replace(b'; filename="private.bin"', b"") + b"private" + END,
        b"--part--\r\n",
        b"private",
    ],
    ids=[
        "truncated-batch",
        "path",
        "windows-path",
        "nul",
        "header-injection",
        "bad-utf8",
        "wrong-field",
        "duplicate-disposition",
        "empty-first-disposition",
        "missing-disposition",
        "duplicate-filename",
        "duplicate-name",
        "no-filename",
        "empty",
        "bad-boundary",
    ],
)
def test_invalid_or_truncated_multipart(
    client: TestClient, path: str, body: bytes, s3_client: Any, bucket_name: str
) -> None:
    response = client.post(path, headers=MULTIPART, content=iter([body]))
    assert response.status_code == 422
    assert "private" not in response.text and "injected" not in response.text
    assert client.get(path).json() == []
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0


@pytest.mark.parametrize(
    "content_types",
    [
        ["multipart/form-data; boundary=part", "multipart/form-data; boundary=private"],
        ['multipart/form-data; Boundary = "private"; boundary=part'],
        [r'multipart/form-data; boundary=part; note="a\\"; boundary=other; extra="b\\"'],
    ],
    ids=["duplicate-header", "conflicting-boundaries", "conflicting-boundaries-escaped"],
)
def test_ambiguous_content_type_does_not_publish(
    client: TestClient, path: str, content_types: list[str], s3_client: Any, bucket_name: str
) -> None:
    headers = [("Content-Type", value) for value in content_types]
    response = client.post(path, headers=headers, content=PART + b"private" + END)
    assert response.status_code == 422 and "private" not in response.text
    assert client.get(path).json() == []
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0


def test_validation_before_lookup_without_echo(client: TestClient) -> None:
    path = f"/tasks/{uuid4()}/attachments"
    invalid_upload = client.post(path, json={"private": True})
    assert invalid_upload.status_code == 422 and "private" not in invalid_upload.text
    for response in [
        client.post(path, files={"files": ("../private", b"private")}),
        client.post(path, headers={"Content-Type": "multipart/form-data"}, content=b"private"),
        client.get(path + "/private"),
        client.get("/tasks/private/attachments"),
    ]:
        assert response.status_code == 422 and "private" not in response.text
        assert response.json() == invalid_upload.json()


def test_multipart_limits(client: TestClient, path: str, s3_client: Any, bucket_name: str) -> None:
    payload = b"x" * 10_000_000
    response = client.post(path, files={"files": ("exact", payload)})
    assert response.status_code == 201 and response.json()[0]["size"] == 10_000_000
    too_large = client.post(path, headers=MULTIPART, content=iter([PART, payload, b"x", END]))
    assert "content-length" not in too_large.request.headers
    assert too_large.status_code == 413 and "private" not in too_large.text
    for count in (11, 10):
        too_many = client.post(path, files=[("files", ("private", b"x"))] * count)
        assert too_many.status_code == 409 and "private" not in too_many.text
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 1


def test_task_list_unchanged(
    client: TestClient, path: str, s3_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read_tasks() -> tuple[list[Any], list[str]]:
        queries: list[str] = []

        def collect(_conn: Any, _cursor: Any, statement: str, *args: Any) -> None:
            queries.append(statement)

        event.listen(Engine, "before_cursor_execute", collect)
        try:
            with monkeypatch.context() as patch:
                for method in ("put_object", "get_object", "delete_object", "list_objects_v2"):
                    patch.setattr(s3_client, method, forbid_storage)
                responses = [client.get("/tasks"), client.get(path.removesuffix("/attachments"))]
                assert all(response.status_code == 200 for response in responses)
                assert len(queries) == 4 and not any("attachment" in q for q in queries)
                return [response.json() for response in responses], queries
        finally:
            event.remove(Engine, "before_cursor_execute", collect)

    before = read_tasks()
    attach(client, path)
    assert read_tasks() == before


def expire_intents(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("UPDATE attachment_outbox SET due_at = now()")


def unavailable(**kwargs: Any) -> None:
    raise OSError("private SDK details")


@pytest.mark.parametrize(
    ("cascade", "residual", "backlog"),
    [(True, False, 1), (True, True, 1), (False, True, 10), (False, True, 1)],
)
def test_delete_prioritizes_published_objects_over_due_reservations(
    client: TestClient,
    path: str,
    database_engine: Engine,
    s3_client: Any,
    bucket_name: str,
    object_store: S3ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    cascade: bool,
    residual: bool,
    backlog: int,
) -> None:
    put = s3_client.put_object

    def interrupted_put(**kwargs: Any) -> None:
        if residual:
            put(**kwargs)
        unavailable()

    with monkeypatch.context() as patch:
        patch.setattr(s3_client, "put_object", interrupted_put)
        failed = client.post(path, files=[("files", ("old", b"old"))] * backlog)
        assert failed.status_code == 503
    before = s3_client.list_objects_v2(Bucket=bucket_name)
    assert before["KeyCount"] == int(residual)
    expire_intents(database_engine)
    items = attach(client, path, 10 if cascade else 1)
    url = path.removesuffix("/attachments") if cascade else path + "/" + items[0]["id"]
    assert client.delete(url).status_code == 204
    after = s3_client.list_objects_v2(Bucket=bucket_name)
    assert after["KeyCount"] == before["KeyCount"]
    if residual:
        assert after["Contents"][0]["Key"] == before["Contents"][0]["Key"]
    assert AttachmentOutbox(sessionmaker(database_engine), object_store).drain() == backlog
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0


@pytest.mark.parametrize(
    "cascade,stalled",
    [(False, False), (True, False), (False, True)],
    ids=["attachment", "task", "stalled-worker"],
)
def test_delete_waits_for_competing_cleanup_with_a_timeout(
    client: TestClient,
    path: str,
    database_engine: Engine,
    s3_client: Any,
    bucket_name: str,
    object_store: S3ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    cascade: bool,
    stalled: bool,
) -> None:
    [item] = attach(client, path)
    url = path.removesuffix("/attachments") if cascade else path + "/" + item["id"]
    outbox = AttachmentOutbox(sessionmaker(database_engine), object_store)
    committed, deleting, release = Event(), Event(), Event()
    delete = s3_client.delete_object

    def gated_delete(**kwargs: Any) -> None:
        deleting.set()
        assert release.wait(10)
        delete(**kwargs)

    def periodic_drain() -> int:
        assert committed.wait(5)
        return outbox.drain()

    def after_commit(_session: Session) -> None:
        committed.set()
        assert deleting.wait(5)  # Give the periodic drain the lock before immediate cleanup.

    monkeypatch.setattr(s3_client, "delete_object", gated_delete)
    with ThreadPoolExecutor(max_workers=2) as executor:
        worker = executor.submit(periodic_drain)
        event.listen(Session, "after_commit", after_commit, once=True)
        try:
            response = executor.submit(client.delete, url)
            assert deleting.wait(5)
            with pytest.raises(TimeoutError):
                response.result(timeout=0.25)
            if stalled:
                assert response.result(timeout=6).status_code == 204
            assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 1
        finally:
            release.set()
            event.remove(Session, "after_commit", after_commit)
        if not stalled:
            assert response.result(timeout=5).status_code == 204
            assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0
        assert worker.result(timeout=5) == 1
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0


@pytest.mark.parametrize("count", [0, 10])
def test_cascade_excludes_reservation_expiring_between_commit_and_cleanup(
    client: TestClient,
    path: str,
    database_engine: Engine,
    s3_client: Any,
    bucket_name: str,
    monkeypatch: pytest.MonkeyPatch,
    count: int,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(s3_client, "put_object", unavailable)
        assert client.post(path, files={"files": ("old", b"old")}).status_code == 503
    with database_engine.connect() as connection:
        reservation = connection.exec_driver_sql("SELECT id FROM attachment_outbox").scalar_one()
    if count:
        attach(client, path, count)
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == count

    def expire_after_commit(_session: Session) -> None:
        with database_engine.begin() as connection:
            assert connection.exec_driver_sql("SELECT count(*) FROM tasks").scalar_one() == 0
            expired = connection.exec_driver_sql(
                "UPDATE attachment_outbox SET due_at = clock_timestamp() "
                "WHERE due_at > now() RETURNING id"
            ).scalar_one()
            assert expired == reservation

    event.listen(Session, "after_commit", expire_after_commit, once=True)
    try:
        assert client.delete(path.removesuffix("/attachments")).status_code == 204
    finally:
        event.remove(Session, "after_commit", expire_after_commit)
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0
    with database_engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT id, due_at <= now() FROM attachment_outbox"
        ).one() == (reservation, True)


def test_cascade_does_not_pick_up_reservations_expiring_during_cleanup(
    client: TestClient,
    path: str,
    database_engine: Engine,
    s3_client: Any,
    bucket_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(s3_client, "put_object", unavailable)
        assert client.post(path, files={"files": ("old", b"old")}).status_code == 503
    attach(client, path, 10)
    delete = s3_client.delete_object

    def delete_and_expire(**kwargs: Any) -> None:
        delete(**kwargs)
        with database_engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE attachment_outbox SET due_at = now() WHERE due_at > now()"
            )

    with monkeypatch.context() as patch:
        patch.setattr(s3_client, "delete_object", delete_and_expire)
        assert client.delete(path.removesuffix("/attachments")).status_code == 204
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0
    with database_engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT due_at <= now() FROM attachment_outbox"
        ).scalar_one()


def test_partial_put_recovery(
    client: TestClient,
    path: str,
    database_engine: Engine,
    s3_client: Any,
    bucket_name: str,
    object_store: S3ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put = s3_client.put_object

    def fail_second(**kwargs: Any) -> Any:
        if s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"]:
            unavailable()
        return put(**kwargs)

    monkeypatch.setattr(s3_client, "put_object", fail_second)
    response = client.post(
        path, files=[("files", ("private", b"first")), ("files", ("b", b"last"))]
    )
    assert response.status_code == 503 and "private" not in response.text
    assert client.get(path).json() == []
    [stored] = s3_client.list_objects_v2(Bucket=bucket_name)["Contents"]
    assert s3_client.get_object(Bucket=bucket_name, Key=stored["Key"])["Body"].read() == b"first"
    expire_intents(database_engine)
    assert AttachmentOutbox(sessionmaker(database_engine), object_store).drain() == 2
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0


def test_get_unavailable(
    client: TestClient, path: str, monkeypatch: pytest.MonkeyPatch, s3_client: Any
) -> None:
    [item] = attach(client, path)
    url = path + "/" + item["id"]
    with monkeypatch.context() as patch:
        patch.setattr(s3_client, "get_object", unavailable)
        response = client.get(url)
        assert response.status_code == 503 and "private" not in response.text
    assert client.get(url).content == b"data"


def test_delete_retry_after_restart(
    database_engine: Engine,
    database_url: str,
    jwt_secret: str,
    account_factory: AccountFactory,
    object_store: S3ObjectStore,
    bucket_name: str,
    s3_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as client:
        _, headers = account_factory(client, "retry@example.com")
        client.headers.update(headers)
        path = create_task(client) + "/attachments"
        [item] = attach(client, path)
        url = path + "/" + item["id"]
        with monkeypatch.context() as patch:
            patch.setattr(s3_client, "delete_object", unavailable)
            assert client.delete(url).status_code == 204
        assert client.get(url).status_code == 404
        assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 1
        with database_engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT due_at > now() FROM attachment_outbox"
            ).scalar_one()

    expire_intents(database_engine)
    monkeypatch.setattr("src.adapters.http.attachment_cleanup.CLEANUP_INTERVAL", 0.05)
    with TestClient(create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)):
        deadline = monotonic() + 5
        while s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"]:
            assert monotonic() < deadline, "Periodic deletion timed out"
            sleep(0.05)


def test_last_slot_race(
    client: TestClient,
    path: str,
    database_engine: Engine,
    s3_client: Any,
    bucket_name: str,
    object_store: S3ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attach(client, path, 9)
    barrier = Barrier(2, timeout=10)
    put = s3_client.put_object

    def simultaneous_put(**kwargs: Any) -> Any:
        result = put(**kwargs)
        barrier.wait()
        return result

    monkeypatch.setattr(s3_client, "put_object", simultaneous_put)

    def upload(name: str) -> int:
        return client.post(path, files={"files": (name, b"last")}).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(upload, ["one", "two"])) == [201, 409]
    items = client.get(path).json()
    assert len(items) == 10
    expire_intents(database_engine)
    assert AttachmentOutbox(sessionmaker(database_engine), object_store).drain() == 1
    objects = s3_client.list_objects_v2(Bucket=bucket_name)
    assert objects["KeyCount"] == 10
    assert {obj["Key"] for obj in objects["Contents"]} == {
        f"attachments/{item['id']}" for item in items
    }


@pytest.mark.parametrize("cascade", [False, True])
def test_failed_drain_does_not_reverse_committed_delete(
    client: TestClient,
    path: str,
    monkeypatch: pytest.MonkeyPatch,
    database_engine: Engine,
    cascade: bool,
) -> None:
    [item] = attach(client, path)
    url = path + "/" + item["id"]

    def fail_drain(*args: Any, **kwargs: Any) -> None:
        raise SQLAlchemyError("private transient failure")

    monkeypatch.setattr(AttachmentOutbox, "drain", fail_drain)
    assert client.delete(path.removesuffix("/attachments") if cascade else url).status_code == 204
    assert client.get(url).status_code == 404
    with database_engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id FROM attachment_outbox").scalar_one() == UUID(
            item["id"]
        )
