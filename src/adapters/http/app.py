from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from os import getenv
from secrets import token_hex

import anyio
import sentry_sdk
from fastapi import FastAPI, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import sessionmaker

from src.adapters.http import attachment_routes, auth_routes, routes
from src.adapters.http.attachment_cleanup import run_cleanup
from src.adapters.persistence.attachment_outbox import AttachmentOutbox
from src.adapters.persistence.database import create_postgresql_engine
from src.adapters.security.jwt_tokens import JwtTokenCodec, resolve_jwt_secret
from src.adapters.security.passwords import Argon2PasswordHasher
from src.adapters.storage.s3 import create_s3_store
from src.domain.task import StepNotFoundError, TaskCompletionControlledByStepsError
from src.services.attachment_service import ObjectStore
from src.services.task_service import TaskNotFoundError


def create_app(
    database_url: str | None = None,
    *,
    jwt_secret: str | None = None,
    object_store: ObjectStore | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as resources:
            engine = create_postgresql_engine(database_url)
            resources.push_async_callback(run_in_threadpool, engine.dispose)
            application.state.jwt_codec = JwtTokenCodec(resolve_jwt_secret(jwt_secret))
            hasher = Argon2PasswordHasher()
            application.state.password_hasher = hasher
            application.state.dummy_hash = hasher.hash(token_hex(32))
            application.state.session_factory = sessionmaker(bind=engine)
            store = object_store
            if store is None:
                store = await run_in_threadpool(create_s3_store)
                resources.push_async_callback(run_in_threadpool, store.close)
            application.state.object_store = store
            outbox = AttachmentOutbox(application.state.session_factory, store)
            application.state.attachment_outbox = outbox
            async with anyio.create_task_group() as workers:
                workers.start_soon(run_cleanup, outbox)
                try:
                    yield
                finally:
                    workers.cancel_scope.cancel()

    application = FastAPI(
        title="Todo List", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    application.include_router(auth_routes.router)
    application.include_router(routes.router)
    application.include_router(attachment_routes.router)

    @application.exception_handler(TaskNotFoundError)
    @application.exception_handler(StepNotFoundError)
    async def not_found(
        _request: Request, error: TaskNotFoundError | StepNotFoundError
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(error)})

    @application.exception_handler(TaskCompletionControlledByStepsError)
    async def completion_conflict(
        _request: Request, error: TaskCompletionControlledByStepsError
    ) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(error)})

    return application


def _create_app_from_env() -> FastAPI:
    dsn = getenv("SENTRY_DSN", "").strip()
    if dsn:
        invalid_rate = "SENTRY_TRACES_SAMPLE_RATE must be a number between 0 and 1."
        try:
            sample_rate = float(getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1"))
        except ValueError:
            raise ValueError(invalid_rate) from None
        if not 0 <= sample_rate <= 1:
            raise ValueError(invalid_rate)
        sentry_sdk.init(
            dsn=dsn,
            traces_sample_rate=sample_rate or None,
            data_collection={
                "user_info": False,
                "http_bodies": [],
                "http_headers": {"request": {"mode": "off"}},
                "cookies": {"mode": "off"},
                "url_query_params": {"mode": "off"},
                "stack_frame_variables": False,
                "database_query_data": False,
            },
        )

    return create_app()


app = _create_app_from_env()
