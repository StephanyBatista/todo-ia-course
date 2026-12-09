from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient

from src.adapters.http.app import create_app
from src.adapters.persistence.database import resolve_postgresql_url


POSTGRESQL_URL = "postgresql://todo:example%40%3A%25%2F@unused.invalid/todo"


@pytest.mark.parametrize(
    "database_url",
    ["sqlite:///unused.db", "postgresql+psycopg2://localhost/todo", "postgresql://localhost"],
)
def test_resolve_postgresql_url_requires_psycopg_and_database_name(database_url: str) -> None:
    with pytest.raises(ValueError, match="must be a PostgreSQL URL using psycopg with a database name"):
        resolve_postgresql_url(database_url)


def test_resolve_postgresql_url_does_not_report_malformed_credentials() -> None:
    with pytest.raises(ValueError, match=r"^TODO_DATABASE_URL is not a valid database URL\.$") as error:
        resolve_postgresql_url("postgresql://user:example-secret@localhost:invalid/todo")
    assert error.value.__suppress_context__


def test_resolve_postgresql_url_defaults_to_psycopg_and_preserves_encoded_password() -> None:
    url = resolve_postgresql_url(POSTGRESQL_URL)
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "example@:%/"
    assert "example" not in str(url)


def test_create_app_requires_a_database_url_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TODO_DATABASE_URL", raising=False)
    app = create_app()
    with pytest.raises(ValueError, match="TODO_DATABASE_URL is required"), TestClient(app):
        pass


@pytest.mark.parametrize("database_url", [None, POSTGRESQL_URL])
def test_create_app_configures_postgresql_at_startup_without_connecting(
    database_url: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = Mock(side_effect=AssertionError("App startup must not connect to the database."))
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setenv("TODO_DATABASE_URL", "invalid-before-startup")
    app = create_app(database_url=database_url)
    if database_url is None:
        monkeypatch.setenv("TODO_DATABASE_URL", POSTGRESQL_URL)

    with TestClient(app) as client:
        assert client.get("/openapi.json").status_code == 200

    connect.assert_not_called()
