import re
from collections.abc import Callable, Coroutine
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.adapters.persistence.user_repository import SqlAlchemyUserRepository
from src.adapters.security.jwt_tokens import InvalidTokenError

_BEARER = re.compile(r"Bearer +([a-z0-9._~+/-]+=*)", re.IGNORECASE | re.ASCII)
_VALIDATION_LOCATIONS = {
    "body",
    "path",
    "task_id",
    "step_id",
    "title",
    "steps",
    "completed",
    "due_at",
}


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer_token(request: Request) -> str:
    authorizations = request.headers.getlist("authorization")
    if len(authorizations) == 1:
        bearer = _BEARER.fullmatch(authorizations[0].strip(" \t"))
        if bearer is not None:
            return bearer.group(1)
    raise _unauthorized()


def _user_exists(session_factory: sessionmaker[Session], user_id: UUID) -> bool:
    with session_factory() as session:
        return SqlAlchemyUserRepository(session).exists(user_id)


class ProtectedTaskRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle_request = super().get_route_handler()

        async def handle_protected_task(request: Request) -> Response:
            token = _bearer_token(request)
            try:
                user_id = request.app.state.jwt_codec.subject(token)
            except InvalidTokenError:
                raise _unauthorized() from None
            if not await run_in_threadpool(
                _user_exists, request.app.state.session_factory, user_id
            ):
                raise _unauthorized()

            request.state.user_id = user_id
            try:
                return await handle_request(request)
            except StarletteHTTPException as error:
                # FastAPI wraps an invalid JSON encoding in an HTTP 400.
                if error.status_code == status.HTTP_400_BAD_REQUEST and isinstance(
                    error.__cause__, UnicodeDecodeError
                ):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=error.detail
                    ) from None
                raise

        return handle_protected_task


class TaskRoute(ProtectedTaskRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle_request = super().get_route_handler()

        async def handle_task(request: Request) -> Response:
            try:
                return await handle_request(request)
            except RequestValidationError as error:
                # Even validation locations can include user input (extra JSON keys).
                details = [
                    {
                        "loc": [
                            part
                            if isinstance(part, int) or part in _VALIDATION_LOCATIONS
                            else "unknown"
                            for part in entry["loc"]
                        ],
                        "type": entry["type"],
                        "msg": "Invalid task request.",
                    }
                    for entry in error.errors()
                ]
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=details
                ) from None

        return handle_task


def get_current_user_id(request: Request) -> UUID:
    return request.state.user_id
