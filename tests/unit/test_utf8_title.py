import pytest
from sqlalchemy.dialects.postgresql.psycopg import dialect

from src.adapters.persistence.utf8_title import Utf8Title


@pytest.mark.parametrize("title", ["Ler", "\x00", "Cafe\u0301\x00🥐", "選" * 199 + "\x00"])
def test_utf8_title_round_trips_as_utf8_bytes(title: str) -> None:
    postgres = dialect()
    title_type = Utf8Title().dialect_impl(postgres)
    bind = title_type.bind_processor(postgres)
    result = title_type.result_processor(postgres, None)

    encoded = bind(title)
    assert encoded == title.encode("utf-8")
    assert result(encoded) == title


def test_utf8_title_preserves_none() -> None:
    postgres = dialect()
    title_type = Utf8Title().dialect_impl(postgres)

    assert title_type.bind_processor(postgres)(None) is None
    assert title_type.result_processor(postgres, None)(None) is None


def test_utf8_title_rejects_invalid_utf8_bytes() -> None:
    postgres = dialect()
    title_type = Utf8Title().dialect_impl(postgres)

    with pytest.raises(UnicodeDecodeError):
        title_type.result_processor(postgres, None)(b"\xff")
