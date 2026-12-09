from src.adapters.security.passwords import Argon2PasswordHasher


def test_argon2id_salts_and_preserves_password_exactly() -> None:
    hasher = Argon2PasswordHasher()
    password = "  sample password  "

    first = hasher.hash(password)
    second = hasher.hash(password)

    assert first.startswith("$argon2id$") and first != second
    assert hasher.verify(password, first)
    assert not hasher.verify(password.strip(), first)
    assert not hasher.verify(password, "invalid")
