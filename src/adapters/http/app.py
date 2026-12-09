from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from secrets import token_hex

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import sessionmaker

from src.adapters.http import auth_routes, routes
from src.adapters.persistence.database import create_postgresql_engine
from src.adapters.security.jwt_tokens import JwtTokenCodec, resolve_jwt_secret
from src.adapters.security.passwords import Argon2PasswordHasher
from src.domain.task import StepNotFoundError, TaskCompletionControlledByStepsError
from src.services.task_service import TaskNotFoundError


def create_app(database_url: str | None = None, *, jwt_secret: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_postgresql_engine(database_url)
        try:
            application.state.jwt_codec = JwtTokenCodec(resolve_jwt_secret(jwt_secret))
            hasher = Argon2PasswordHasher()
            application.state.password_hasher = hasher
            application.state.dummy_hash = hasher.hash(token_hex(32))
            application.state.session_factory = sessionmaker(bind=engine)
            yield
        finally:
            engine.dispose()

    application = FastAPI(
        title="Todo List", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    application.include_router(auth_routes.router)
    application.include_router(routes.router)

    @application.exception_handler(TaskNotFoundError)
    @application.exception_handler(StepNotFoundError)
    async def not_found(_request: Request, error: TaskNotFoundError | StepNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(error)}
        )

    @application.exception_handler(TaskCompletionControlledByStepsError)
    async def completion_conflict(
        _request: Request, error: TaskCompletionControlledByStepsError
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(error)})

    return application


app = create_app()
