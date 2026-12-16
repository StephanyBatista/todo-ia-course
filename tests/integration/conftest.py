from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect
from testcontainers.community.postgres import PostgresContainer

from src.adapters.http.app import create_app
from src.adapters.persistence.database import create_postgresql_engine

TEST_PASSWORD = "synthetic-task-test-password"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with PostgresContainer(
        "postgres:17",
        username="todo_test",
        password="test@:%/+$",
        dbname="todo_test",
        driver="psycopg",
    ) as postgres:
        yield postgres.get_connection_url()


@pytest.fixture(scope="session")
def jwt_secret() -> str:
    return "12ab" * 16


@pytest.fixture(scope="session")
def alembic_config(database_url: str) -> Config:
    config = Config(Path(__file__).resolve().parents[2] / "alembic.ini")
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture(scope="session")
def database_engine(database_url: str, alembic_config: Config) -> Iterator[Engine]:
    engine = create_postgresql_engine(database_url)
    try:
        assert inspect(engine).get_table_names() == []
        command.upgrade(alembic_config, "head")
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def clean_tables(database_engine: Engine) -> Iterator[None]:
    yield
    with database_engine.begin() as connection:
        connection.exec_driver_sql(
            "TRUNCATE TABLE attachment_outbox, task_attachments, task_steps, tasks, users"
        )


@pytest.fixture
def anonymous_client(database_url: str, jwt_secret: str) -> Iterator[TestClient]:
    with TestClient(create_app(database_url, jwt_secret=jwt_secret)) as test_client:
        yield test_client


@pytest.fixture
def account_factory() -> Callable[[TestClient, str], tuple[UUID, dict[str, str]]]:
    def register_and_login(
        client: TestClient, email: str, password: str = TEST_PASSWORD
    ) -> tuple[UUID, dict[str, str]]:
        credentials = {"email": email, "password": password}
        registered = client.post("/users", json=credentials)
        assert registered.status_code == 201
        logged_in = client.post("/login", json=credentials)
        assert logged_in.status_code == 200
        access_token = logged_in.json()["access_token"]
        return UUID(registered.json()["id"]), {"Authorization": f"Bearer {access_token}"}

    return register_and_login


@pytest.fixture
def client(
    database_url: str,
    jwt_secret: str,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
) -> Iterator[TestClient]:
    with TestClient(create_app(database_url, jwt_secret=jwt_secret)) as test_client:
        _, headers = account_factory(test_client, "tasks@example.com")
        test_client.headers.update(headers)
        yield test_client


@pytest.fixture
def owner_id(
    anonymous_client: TestClient,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
) -> UUID:
    user_id, _ = account_factory(anonymous_client, "repository@example.com")
    return user_id
