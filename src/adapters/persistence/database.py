import os

from sqlalchemy import URL, Engine, create_engine, make_url
from sqlalchemy.exc import ArgumentError


def resolve_postgresql_url(database_url: str | URL | None = None) -> URL:
    if database_url is None:
        database_url = os.getenv("TODO_DATABASE_URL")
    if not database_url:
        raise ValueError("TODO_DATABASE_URL is required.")

    try:
        url = make_url(database_url)
    except ArgumentError, ValueError:
        raise ValueError("TODO_DATABASE_URL is not a valid database URL.") from None

    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg" or not url.database:
        raise ValueError(
            "TODO_DATABASE_URL must be a PostgreSQL URL using psycopg with a database name."
        )
    return url


def create_postgresql_engine(database_url: str | URL | None = None) -> Engine:
    url = resolve_postgresql_url(database_url)
    options = url.normalized_query.get("options", (os.getenv("PGOPTIONS", ""),))[-1]
    # psycopg's text loader needs ISO timestamps in Python's representable range.
    return create_engine(
        url,
        isolation_level="READ COMMITTED",
        connect_args={"options": f"{options} -c DateStyle=ISO,YMD -c TimeZone=UTC"},
    )
