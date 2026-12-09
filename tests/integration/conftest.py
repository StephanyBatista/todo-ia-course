from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect
from testcontainers.community.postgres import PostgresContainer

from src.adapters.http.app import create_app
from src.adapters.persistence.database import create_postgresql_engine


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with PostgresContainer(
        "postgres:17", username="todo_test", password="test@:%/+$", dbname="todo_test", driver="psycopg"
    ) as postgres:
        yield postgres.get_connection_url()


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
def clean_task_tables(database_engine: Engine) -> Iterator[None]:
    yield
    with database_engine.begin() as connection:
        connection.exec_driver_sql("TRUNCATE TABLE task_steps, tasks")


@pytest.fixture
def client(database_url: str, clean_task_tables: None) -> Iterator[TestClient]:
    with TestClient(create_app(database_url)) as test_client:
        yield test_client
