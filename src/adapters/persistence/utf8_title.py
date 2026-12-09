from sqlalchemy import LargeBinary, TypeDecorator
from sqlalchemy.engine import Dialect


class Utf8Title(TypeDecorator[str]):
    """Store titles as UTF-8 bytes because PostgreSQL text cannot contain U+0000."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Dialect) -> bytes | None:
        return None if value is None else value.encode("utf-8")

    def process_result_value(self, value: bytes | None, dialect: Dialect) -> str | None:
        return None if value is None else value.decode("utf-8")
