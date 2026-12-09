from alembic import context

from src.adapters.persistence.database import create_postgresql_engine, resolve_postgresql_url
from src.adapters.persistence.task_repository import Base


database_url = context.config.attributes.get("database_url")

if context.is_offline_mode():
    context.configure(
        url=resolve_postgresql_url(database_url),
        target_metadata=Base.metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_postgresql_engine(database_url)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
