from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient

from src.adapters.http.app import create_app
from src.adapters.http.attachment_cleanup import run_cleanup
from src.adapters.persistence.attachment_outbox import AttachmentOutbox
from src.adapters.persistence.database import resolve_postgresql_url
from src.adapters.storage.s3 import S3ObjectStore
from tests.unit.test_attachment_service import InMemoryObjectStore

POSTGRESQL_URL = "postgresql://todo:example%40%3A%25%2F@unused.invalid/todo"
TEST_JWT_SECRET = "12ab" * 16


@pytest.mark.parametrize(
    "database_url",
    ["sqlite:///unused.db", "postgresql+psycopg2://localhost/todo", "postgresql://localhost"],
)
def test_resolve_postgresql_url_requires_psycopg_and_database_name(database_url: str) -> None:
    with pytest.raises(
        ValueError, match="must be a PostgreSQL URL using psycopg with a database name"
    ):
        resolve_postgresql_url(database_url)


def test_resolve_postgresql_url_does_not_report_malformed_credentials() -> None:
    with pytest.raises(
        ValueError, match=r"^TODO_DATABASE_URL is not a valid database URL\.$"
    ) as error:
        resolve_postgresql_url("postgresql://user:example-secret@localhost:invalid/todo")
    assert error.value.__suppress_context__


def test_resolve_postgresql_url_defaults_to_psycopg_and_preserves_encoded_password() -> None:
    url = resolve_postgresql_url(POSTGRESQL_URL)
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "example@:%/"
    assert "example" not in str(url)


def test_create_app_requires_a_database_url_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TODO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TODO_JWT_SECRET", raising=False)
    app = create_app()
    with pytest.raises(ValueError, match="TODO_DATABASE_URL is required"), TestClient(app):
        pass


def test_create_app_requires_a_jwt_secret_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TODO_JWT_SECRET", raising=False)
    with pytest.raises(ValueError, match="TODO_JWT_SECRET"), TestClient(create_app(POSTGRESQL_URL)):
        pass


@pytest.mark.parametrize("database_url", [None, POSTGRESQL_URL])
def test_create_app_configures_postgresql_at_startup_without_connecting(
    database_url: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = Mock(side_effect=AssertionError("App startup must not connect to the database."))
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setenv("TODO_DATABASE_URL", "invalid-before-startup")
    monkeypatch.setenv("TODO_JWT_SECRET", "invalid-before-startup")
    app = create_app(database_url=database_url, object_store=InMemoryObjectStore())
    if database_url is None:
        monkeypatch.setenv("TODO_DATABASE_URL", POSTGRESQL_URL)
    monkeypatch.setenv("TODO_JWT_SECRET", TEST_JWT_SECRET)

    with TestClient(app):
        pass

    connect.assert_not_called()


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_create_app_does_not_publish_documentation(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TODO_JWT_SECRET", TEST_JWT_SECRET)
    with TestClient(create_app(POSTGRESQL_URL, object_store=InMemoryObjectStore())) as client:
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("injected", [False, True], ids=["owned", "injected"])
def test_create_app_closes_only_owned_s3_client_after_cleanup_stops(
    monkeypatch: pytest.MonkeyPatch, injected: bool
) -> None:
    events: list[str] = []

    async def worker(outbox: AttachmentOutbox) -> None:
        try:
            await run_cleanup(outbox)
        finally:
            events.append("worker stopped")

    sdk = Mock()
    sdk.close.side_effect = lambda: events.append("client closed")
    store = S3ObjectStore(sdk, "unit-test")
    monkeypatch.setattr("src.adapters.http.app.create_s3_store", lambda: store)
    monkeypatch.setattr("src.adapters.http.app.run_cleanup", worker)
    app = create_app(
        POSTGRESQL_URL, jwt_secret=TEST_JWT_SECRET, object_store=store if injected else None
    )
    with TestClient(app):
        assert not events
    assert events == (["worker stopped"] if injected else ["worker stopped", "client closed"])


def test_storage_settings_are_required_only_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TODO_S3_BUCKET", raising=False)
    app = create_app(POSTGRESQL_URL, jwt_secret=TEST_JWT_SECRET)
    with pytest.raises(ValueError, match="TODO_S3_BUCKET is required"), TestClient(app):
        pass
