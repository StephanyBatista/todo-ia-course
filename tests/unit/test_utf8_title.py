import pytest
from sqlalchemy.dialects.postgresql.psycopg import dialect

from src.adapters.persistence.utf8_title import Utf8Title


@pytest.mark.parametrize("title", ["Ler", "\x00", "Cafe\u0301\x00🥐", "選" * 199 + "\x00"])
def test_utf8_title_round_trips_as_utf8_bytes(title: str) -> None:
    postgres = dialect()
    title_type = Utf8Title().dialect_impl(postgres)
    bind = title_type.bind_processor(postgres)
    result = title_type.result_processor(postgres, None)

    assert bind is not None and result is not None
    encoded = bind(title)
    assert encoded == title.encode("utf-8")
    assert result(encoded) == title


def test_utf8_title_preserves_none() -> None:
    postgres = dialect()
    title_type = Utf8Title().dialect_impl(postgres)

    bind = title_type.bind_processor(postgres)
    result = title_type.result_processor(postgres, None)

    assert bind is not None and result is not None
    assert bind(None) is None
    assert result(None) is None


def test_utf8_title_rejects_invalid_utf8_bytes() -> None:
    postgres = dialect()
    title_type = Utf8Title().dialect_impl(postgres)

    result = title_type.result_processor(postgres, None)

    assert result is not None
    with pytest.raises(UnicodeDecodeError):
        result(b"\xff")
