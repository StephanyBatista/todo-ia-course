from time import time
from uuid import UUID

import jwt
import pytest

from src.adapters.security.jwt_tokens import InvalidTokenError, JwtTokenCodec, resolve_jwt_secret

TEST_SECRET = "aB" * 32
TEST_USER_ID = UUID("f4d7b758-b732-44f5-a177-fe8de726b8e6")


def test_jwt_round_trip_and_lifetime() -> None:
    secret = bytes.fromhex(TEST_SECRET)
    codec = JwtTokenCodec(secret)

    token = codec.issue(TEST_USER_ID)

    assert codec.subject(token) == TEST_USER_ID
    claims = jwt.decode(
        token, secret, algorithms=["HS256"], issuer="todo-list-api", audience="todo-list-api"
    )
    assert type(claims["iat"]) is type(claims["exp"]) is int
    assert claims["exp"] - claims["iat"] == 1800
    assert claims["iss"] == claims["aud"] == "todo-list-api"
    assert claims["sub"] == str(TEST_USER_ID)


@pytest.mark.parametrize(
    ("lifetime", "accepted"),
    [(1800, True), (1801, False)],
    ids=["at-limit", "above-limit"],
)
def test_jwt_enforces_maximum_lifetime(lifetime: int, accepted: bool) -> None:
    secret = bytes.fromhex(TEST_SECRET)
    codec = JwtTokenCodec(secret)
    now = int(time())
    issued_at = now - 1740
    claims = valid_claims(now)
    claims.update(iat=issued_at, exp=issued_at + lifetime)
    token = jwt.encode(claims, secret, algorithm="HS256")

    if accepted:
        assert codec.subject(token) == TEST_USER_ID
    else:
        with pytest.raises(InvalidTokenError):
            codec.subject(token)


@pytest.mark.parametrize(
    "claim",
    ["sub", "iat", "exp", "iss", "aud"],
    ids=["missing-sub", "missing-iat", "missing-exp", "missing-iss", "missing-aud"],
)
def test_jwt_rejects_missing_required_claims(claim: str) -> None:
    secret = bytes.fromhex(TEST_SECRET)
    claims = valid_claims(int(time()))
    del claims[claim]
    token = jwt.encode(claims, secret, algorithm="HS256")

    with pytest.raises(InvalidTokenError):
        JwtTokenCodec(secret).subject(token)


@pytest.mark.parametrize(
    "case",
    [
        "expired",
        "future-iat",
        "exp-equal-to-iat",
        "exp-before-iat",
        "wrong-audience",
        "multiple-audiences",
        "wrong-issuer",
        "not-a-uuid",
        "non-string-sub",
        "string-iat",
        "fractional-iat",
        "boolean-iat",
        "list-iat",
        "string-exp",
        "fractional-exp",
        "boolean-exp",
        "list-exp",
        "infinite-exp",
        "wrong-key",
        "wrong-algorithm",
        "malformed",
        "malformed-unicode",
    ],
)
def test_jwt_rejects_invalid_claims_and_signatures(case: str) -> None:
    secret = bytes.fromhex(TEST_SECRET)
    now = int(time())
    claims = valid_claims(now)
    changes = {
        "expired": {"iat": now - 120, "exp": now - 60},
        "future-iat": {"iat": now + 60},
        "exp-equal-to-iat": {"exp": claims["iat"]},
        "exp-before-iat": {"exp": claims["iat"], "iat": claims["exp"]},
        "wrong-audience": {"aud": "different-api"},
        "multiple-audiences": {"aud": ["todo-list-api", "different-api"]},
        "wrong-issuer": {"iss": "different-api"},
        "not-a-uuid": {"sub": "not-a-uuid"},
        "non-string-sub": {"sub": 1},
        "string-iat": {"iat": str(now - 60)},
        "fractional-iat": {"iat": now - 59.5},
        "boolean-iat": {"iat": True},
        "list-iat": {"iat": []},
        "string-exp": {"exp": str(now + 120)},
        "fractional-exp": {"exp": now + 120.5},
        "boolean-exp": {"exp": True},
        "list-exp": {"exp": []},
        "infinite-exp": {"exp": float("inf")},
    }
    claims.update(changes.get(case, {}))
    if case == "wrong-algorithm":
        secret *= 2
        token = jwt.encode(claims, secret, algorithm="HS384")
    elif case == "malformed":
        token = "not-a-jwt"
    elif case == "malformed-unicode":
        token = "\ud800"
    else:
        signing_key = bytes.fromhex("cd" * 32) if case == "wrong-key" else secret
        token = jwt.encode(claims, signing_key, algorithm="HS256")

    with pytest.raises(InvalidTokenError):
        JwtTokenCodec(secret).subject(token)


def valid_claims(now: int) -> dict[str, object]:
    return {
        "sub": str(TEST_USER_ID),
        "iat": now - 60,
        "exp": now + 120,
        "iss": "todo-list-api",
        "aud": "todo-list-api",
    }


def test_jwt_secret_format_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TODO_JWT_SECRET", raising=False)
    with pytest.raises(ValueError, match="TODO_JWT_SECRET"):
        resolve_jwt_secret()

    monkeypatch.setenv("TODO_JWT_SECRET", TEST_SECRET)
    assert resolve_jwt_secret() == bytes.fromhex(TEST_SECRET)
    explicit_secret = "cd" * 32
    assert resolve_jwt_secret(explicit_secret) == bytes.fromhex(explicit_secret)
    with pytest.raises(ValueError, match="TODO_JWT_SECRET"):
        resolve_jwt_secret("")


def test_jwt_secret_rejects_hexadecimal_key_incompatible_with_hs256() -> None:
    incompatible_secret = b"ssh-ed25519".ljust(32, b"!").hex()

    with pytest.raises(ValueError, match="TODO_JWT_SECRET") as error:
        resolve_jwt_secret(incompatible_secret)

    assert incompatible_secret not in str(error.value)


@pytest.mark.parametrize(
    "invalid_value",
    ["z" * 64, "a" * 63, "a" * 65, " " + TEST_SECRET, TEST_SECRET + "\n", "ab " * 32],
    ids=["non-hex", "short", "long", "leading-space", "trailing-newline", "internal-space"],
)
def test_jwt_secret_rejects_invalid_values_without_echoing_them(
    invalid_value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TODO_JWT_SECRET", invalid_value)

    with pytest.raises(ValueError, match="TODO_JWT_SECRET") as error:
        resolve_jwt_secret()

    assert invalid_value not in str(error.value)
