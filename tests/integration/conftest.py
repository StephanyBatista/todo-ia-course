from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import boto3
import pytest
from alembic import command
from alembic.config import Config
from botocore.config import Config as S3Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

from src.adapters.http.app import create_app
from src.adapters.persistence.database import create_postgresql_engine
from src.adapters.storage.s3 import S3ObjectStore

TEST_PASSWORD = "synthetic-task-test-password"
MINIO_IMAGE = "docker.io/bitnamilegacy/minio:2025.7.23-debian-12-r3"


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
def anonymous_client(
    database_url: str, jwt_secret: str, object_store: S3ObjectStore
) -> Iterator[TestClient]:
    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as test_client:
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
    object_store: S3ObjectStore,
    jwt_secret: str,
    account_factory: Callable[[TestClient, str], tuple[UUID, dict[str, str]]],
) -> Iterator[TestClient]:
    with TestClient(
        create_app(database_url, jwt_secret=jwt_secret, object_store=object_store)
    ) as test_client:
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


@pytest.fixture(scope="session")
def s3_client() -> Iterator[Any]:
    access_key = "synthetic-minio-id"
    secret_key = "synthetic-minio-secret"
    minio = (
        DockerContainer(MINIO_IMAGE, entrypoint="/opt/bitnami/minio/bin/minio")
        .with_command("server /bitnami/minio/data")
        .with_exposed_ports(9000)
        .with_env("MINIO_ROOT_USER", access_key)
        .with_env("MINIO_ROOT_PASSWORD", secret_key)
        .waiting_for(HttpWaitStrategy(9000, "/minio/health/ready"))
    )
    with minio:
        endpoint = f"http://{minio.get_container_host_ip()}:{minio.get_exposed_port(9000)}"
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name="us-east-1",
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=S3Config(
                s3={"addressing_style": "path"},
                proxies={},
                connect_timeout=3,
                read_timeout=10,
                retries={"mode": "standard", "total_max_attempts": 3},
                ignore_configured_endpoint_urls=True,
            ),
        )
        try:
            yield s3
        finally:
            s3.close()


@pytest.fixture
def bucket_name(s3_client: Any) -> Iterator[str]:
    bucket = f"todo-test-{uuid4().hex}"
    s3_client.create_bucket(Bucket=bucket)
    try:
        yield bucket
    finally:
        paginator = s3_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket):
            for obj in page.get("Contents", []):
                s3_client.delete_object(Bucket=bucket, Key=obj["Key"])
        s3_client.delete_bucket(Bucket=bucket)


@pytest.fixture
def object_store(s3_client: Any, bucket_name: str) -> S3ObjectStore:
    return S3ObjectStore(s3_client, bucket_name)
