import os
import re
from time import time
from uuid import UUID

import jwt

_ALGORITHM = "HS256"
_ISSUER = _AUDIENCE = "todo-list-api"
_LIFETIME_SECONDS = 1800
_REQUIRED_CLAIMS = ["sub", "iat", "exp", "iss", "aud"]


class InvalidTokenError(ValueError):
    pass


def resolve_jwt_secret(value: str | None = None) -> bytes:
    if value is None:
        value = os.environ.get("TODO_JWT_SECRET")
    if value is None or re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        raise ValueError("TODO_JWT_SECRET must be set to 64 hexadecimal characters.")
    secret = bytes.fromhex(value)
    try:
        jwt.get_algorithm_by_name(_ALGORITHM).prepare_key(secret)
    except jwt.InvalidKeyError:
        raise ValueError("TODO_JWT_SECRET is not a valid HS256 key.") from None
    return secret


class JwtTokenCodec:
    def __init__(self, secret: bytes) -> None:
        self._secret = secret

    def issue(self, user_id: UUID) -> str:
        issued_at = int(time())
        return jwt.encode(
            {
                "sub": str(user_id),
                "iat": issued_at,
                "exp": issued_at + _LIFETIME_SECONDS,
                "iss": _ISSUER,
                "aud": _AUDIENCE,
            },
            self._secret,
            algorithm=_ALGORITHM,
        )

    def subject(self, token: str) -> UUID:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[_ALGORITHM],
                issuer=_ISSUER,
                audience=_AUDIENCE,
                options={"require": _REQUIRED_CLAIMS, "strict_aud": True},
            )
        except (jwt.InvalidTokenError, TypeError, OverflowError, UnicodeError):
            raise InvalidTokenError("Invalid token.") from None

        issued_at, expires_at = claims["iat"], claims["exp"]
        if type(issued_at) is not int or type(expires_at) is not int:
            raise InvalidTokenError("Invalid token.")
        if not 0 < expires_at - issued_at <= _LIFETIME_SECONDS:
            raise InvalidTokenError("Invalid token.")
        try:
            return UUID(claims["sub"])
        except ValueError:
            raise InvalidTokenError("Invalid token.") from None
