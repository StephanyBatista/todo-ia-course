from collections.abc import Iterator
from io import StringIO
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from psycopg.errors import RaiseException
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DataError, DBAPIError

from src.adapters.persistence.database import create_postgresql_engine


@pytest.fixture
def migration_database(
    database_engine: Engine, alembic_config: Config
) -> Iterator[tuple[Engine, Config]]:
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
    assert head == "0005"
    command.upgrade(alembic_config, "head")
    command.check(alembic_config)

    with database_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == head
        assert connection.exec_driver_sql("SELECT count(*) FROM tasks").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT count(*) FROM task_steps").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT count(*) FROM users").scalar_one() == 0


def test_alembic_0002_preserves_existing_titles_on_upgrade_and_downgrade(
    migration_database: tuple[Engine, Config],
) -> None:
    engine, config = migration_database
    task_title, step_title = "Cafe\u0301 🥐", "選ぶ" * 100
    command.upgrade(config, "0001")
    insert_titles(engine, task_title, step_title)

    command.upgrade(config, "0002")
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT title FROM tasks"
        ).scalar_one() == task_title.encode("utf-8")
        assert connection.exec_driver_sql(
            "SELECT title FROM task_steps"
        ).scalar_one() == step_title.encode("utf-8")

    command.downgrade(config, "0001")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0001"
        assert connection.exec_driver_sql("SELECT title FROM tasks").scalar_one() == task_title
        assert connection.exec_driver_sql("SELECT title FROM task_steps").scalar_one() == step_title


def test_alembic_0002_rolls_back_downgrade_when_step_title_contains_nul(
    migration_database: tuple[Engine, Config],
) -> None:
    engine, config = migration_database
    task_title, step_title = "Café".encode(), b"Escolher\x00"
    command.upgrade(config, "0002")
    insert_titles(engine, task_title, step_title)

    with pytest.raises(DataError, match="0x00"):
        command.downgrade(config, "0001")

    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0002"
        assert connection.exec_driver_sql("SELECT title FROM tasks").scalar_one() == task_title
        assert connection.exec_driver_sql("SELECT title FROM task_steps").scalar_one() == step_title


def test_alembic_0003_requires_indexed_task_owner_referencing_users(
    migration_database: tuple[Engine, Config],
) -> None:
    engine, config = migration_database
    command.upgrade(config, "0003")

    inspector = inspect(engine)
    columns = {column["name"]: column for column in inspector.get_columns("tasks")}
    assert "owner_id" in columns
    assert not columns["owner_id"]["nullable"]
    indexes = {index["name"]: index["column_names"] for index in inspector.get_indexes("tasks")}
    assert indexes["ix_tasks_owner_id"] == ["owner_id"]
    foreign_keys = {fk["name"]: fk for fk in inspector.get_foreign_keys("tasks")}
    owner_fk = foreign_keys["fk_tasks_owner_id_users"]
    assert owner_fk["constrained_columns"] == ["owner_id"]
    assert owner_fk["referred_table"] == "users"
    assert owner_fk["referred_columns"] == ["id"]


def apply_offline_migration(engine: Engine, config: Config, direction: str, revisions: str) -> None:
    sql = StringIO()
    config.output_buffer = sql
    migrate = command.upgrade if direction == "upgrade" else command.downgrade
    migrate(config, revisions, sql=True)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        try:
            connection.exec_driver_sql(sql.getvalue())
        except DBAPIError:
            connection.exec_driver_sql("ROLLBACK")
            raise


@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline"])
def test_alembic_0003_refuses_upgrade_with_unowned_tasks(
    migration_database: tuple[Engine, Config], offline: bool
) -> None:
    engine, config = migration_database
    command.upgrade(config, "0002")
    insert_titles(engine, b"Tarefa antiga", b"Passo antigo")
    with engine.connect() as connection:
        tasks_before = connection.exec_driver_sql("SELECT * FROM tasks").all()
        steps_before = connection.exec_driver_sql("SELECT * FROM task_steps").all()

    with pytest.raises(DBAPIError) as error:
        if offline:
            apply_offline_migration(engine, config, "upgrade", "0002:0003")
        else:
            command.upgrade(config, "0003")
    assert isinstance(error.value.orig, RaiseException)

    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0002"
        assert not inspect(connection).has_table("users")
        assert connection.exec_driver_sql("SELECT * FROM tasks").all() == tasks_before
        assert connection.exec_driver_sql("SELECT * FROM task_steps").all() == steps_before


@pytest.mark.parametrize("with_task", [False, True], ids=["user-only", "with-task"])
@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline"])
def test_alembic_0003_refuses_downgrade_with_data(
    migration_database: tuple[Engine, Config], with_task: bool, offline: bool
) -> None:
    engine, config = migration_database
    command.upgrade(config, "0003")
    owner_id = uuid4()
    with engine.begin() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0003"
        connection.execute(
            text(
                "INSERT INTO users (id, email, password_hash) VALUES (:id, 'pessoa@example.com', 'test-hash')"
            ),
            {"id": owner_id},
        )
        if with_task:
            connection.execute(
                text(
                    "INSERT INTO tasks (id, title, completed, owner_id) VALUES (:id, :title, false, :owner)"
                ),
                {"id": uuid4(), "title": b"Tarefa privada", "owner": owner_id},
            )
        tasks_before = connection.exec_driver_sql("SELECT * FROM tasks").all()
        users_before = connection.exec_driver_sql("SELECT * FROM users").all()

    with pytest.raises(DBAPIError) as error:
        if offline:
            apply_offline_migration(engine, config, "downgrade", "0003:0002")
        else:
            command.downgrade(config, "0002")
    assert isinstance(error.value.orig, RaiseException)

    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0003"
        assert connection.exec_driver_sql("SELECT * FROM tasks").all() == tasks_before
        assert connection.exec_driver_sql("SELECT * FROM users").all() == users_before


@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline"])
def test_alembic_0003_downgrades_empty_database_to_0002(
    migration_database: tuple[Engine, Config], offline: bool
) -> None:
    engine, config = migration_database
    if offline:
        apply_offline_migration(engine, config, "upgrade", "base:0003")
    else:
        command.upgrade(config, "0003")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0003"

    if offline:
        apply_offline_migration(engine, config, "downgrade", "0003:0002")
    else:
        command.downgrade(config, "0002")

    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0002"
        inspector = inspect(connection)
        assert not inspector.has_table("users")
        assert "owner_id" not in {column["name"] for column in inspector.get_columns("tasks")}


def test_alembic_0005_preserves_existing_tasks_and_attachments(
    migration_database: tuple[Engine, Config],
) -> None:
    engine, config = migration_database
    command.upgrade(config, "0004")
    owner_id, task_id, attachment_id = uuid4(), uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users VALUES (:id, 'pessoa@example.com', 'test-hash')"),
            {"id": owner_id},
        )
        connection.execute(
            text(
                "INSERT INTO tasks (id, title, completed, owner_id) VALUES (:id, :title, false, :owner)"
            ),
            {"id": task_id, "title": b"Tarefa antiga", "owner": owner_id},
        )
        connection.execute(
            text(
                "INSERT INTO task_attachments (id, task_id, name, size) "
                "VALUES (:id, :task_id, 'proof', 1)"
            ),
            {"id": attachment_id, "task_id": task_id},
        )

    command.upgrade(config, "0005")
    with engine.begin() as connection:
        row = connection.exec_driver_sql("SELECT id, title, owner_id, due_at FROM tasks").one()
        assert tuple(row) == (task_id, b"Tarefa antiga", owner_id, None)
        connection.exec_driver_sql("UPDATE tasks SET due_at = '2026-07-20T18:00:00Z'")

    command.downgrade(config, "0004")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0004"
        assert "due_at" not in {c["name"] for c in inspect(connection).get_columns("tasks")}
        row = connection.exec_driver_sql("SELECT id, title, owner_id FROM tasks").one()
        assert tuple(row) == (task_id, b"Tarefa antiga", owner_id)
        assert connection.exec_driver_sql("SELECT id FROM task_attachments").scalar_one() == (
            attachment_id
        )


@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline"])
def test_alembic_0004(migration_database: tuple[Engine, Config], offline: bool) -> None:
    engine, config = migration_database
    command.upgrade(config, "0003")
    if offline:
        apply_offline_migration(engine, config, "upgrade", "0003:0004")
    else:
        command.upgrade(config, "0004")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0004"
        assert inspect(connection).has_table("task_attachments")
        assert inspect(connection).has_table("attachment_outbox")

    if offline:
        apply_offline_migration(engine, config, "downgrade", "0004:0003")
    else:
        command.downgrade(config, "0003")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0003"
        assert not inspect(connection).has_table("task_attachments")
        assert not inspect(connection).has_table("attachment_outbox")
    command.upgrade(config, "0004")


@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline"])
@pytest.mark.parametrize("pending", [False, True], ids=["metadata", "pending"])
def test_alembic_0004_refuses_downgrade_with_data(
    migration_database: tuple[Engine, Config], offline: bool, pending: bool
) -> None:
    engine, config = migration_database
    command.upgrade(config, "0004")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO users (id, email, password_hash) "
            "VALUES (gen_random_uuid(), 'pessoa@example.com', 'test-hash')"
        )
        connection.exec_driver_sql(
            "INSERT INTO tasks (id, title, completed, owner_id) "
            "SELECT gen_random_uuid(), 'Tarefa', false, id FROM users"
        )
        attachment_id = connection.exec_driver_sql(
            "INSERT INTO task_attachments (id, task_id, name, size) "
            "SELECT gen_random_uuid(), id, 'proof', 1 FROM tasks RETURNING id"
        ).scalar_one()
        if pending:
            connection.exec_driver_sql("DELETE FROM tasks")

    with pytest.raises(DBAPIError) as error:
        if offline:
            apply_offline_migration(engine, config, "downgrade", "0004:0003")
        else:
            command.downgrade(config, "0003")
    assert isinstance(error.value.orig, RaiseException)
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0004"
        table = "attachment_outbox" if pending else "task_attachments"
        assert connection.exec_driver_sql(f"SELECT id FROM {table}").scalar_one() == attachment_id
