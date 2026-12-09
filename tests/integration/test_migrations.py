from collections.abc import Iterator
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text
from sqlalchemy.exc import DataError

from src.adapters.persistence.database import create_postgresql_engine


@pytest.fixture
def migration_database(database_engine: Engine, alembic_config: Config) -> Iterator[tuple[Engine, Config]]:
    database_name = f"todo_migration_{uuid4().hex}"
    with database_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.exec_driver_sql(f"CREATE DATABASE {database_name}")
        engine = create_postgresql_engine(database_engine.url.set(database=database_name))
        config = Config(alembic_config.config_file_name)
        config.attributes["database_url"] = engine.url
        try:
            yield engine, config
        finally:
            engine.dispose()
            admin.exec_driver_sql(f"DROP DATABASE {database_name}")


def insert_titles(engine: Engine, task_title: str | bytes, step_title: str | bytes) -> None:
    task_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO tasks (id, title, completed) VALUES (:id, :title, false)"),
            {"id": task_id, "title": task_title},
        )
        connection.execute(
            text(
                "INSERT INTO task_steps (id, task_id, position, title, completed) "
                "VALUES (:id, :task_id, 0, :title, false)"
            ),
            {"id": uuid4(), "task_id": task_id, "title": step_title},
        )


def test_alembic_upgrade_head_is_repeatable_for_empty_database(
    database_engine: Engine, alembic_config: Config
) -> None:
    head = ScriptDirectory.from_config(alembic_config).get_current_head()
    command.upgrade(alembic_config, "head")
    command.check(alembic_config)

    with database_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == head
        assert connection.exec_driver_sql("SELECT count(*) FROM tasks").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT count(*) FROM task_steps").scalar_one() == 0


def test_alembic_0002_preserves_existing_titles_on_upgrade_and_downgrade(
    migration_database: tuple[Engine, Config],
) -> None:
    engine, config = migration_database
    task_title, step_title = "Cafe\u0301 🥐", "選ぶ" * 100
    command.upgrade(config, "0001")
    insert_titles(engine, task_title, step_title)

    command.upgrade(config, "0002")
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT title FROM tasks").scalar_one() == task_title.encode("utf-8")
        assert connection.exec_driver_sql("SELECT title FROM task_steps").scalar_one() == step_title.encode("utf-8")

    command.downgrade(config, "0001")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0001"
        assert connection.exec_driver_sql("SELECT title FROM tasks").scalar_one() == task_title
        assert connection.exec_driver_sql("SELECT title FROM task_steps").scalar_one() == step_title


def test_alembic_0002_rolls_back_downgrade_when_step_title_contains_nul(
    migration_database: tuple[Engine, Config],
) -> None:
    engine, config = migration_database
    task_title, step_title = "Café".encode("utf-8"), b"Escolher\x00"
    command.upgrade(config, "0002")
    insert_titles(engine, task_title, step_title)

    with pytest.raises(DataError, match="0x00"):
        command.downgrade(config, "0001")

    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0002"
        assert connection.exec_driver_sql("SELECT title FROM tasks").scalar_one() == task_title
        assert connection.exec_driver_sql("SELECT title FROM task_steps").scalar_one() == step_title
