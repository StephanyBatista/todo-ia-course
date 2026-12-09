from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import sessionmaker

from src.adapters.http.routes import router
from src.adapters.persistence.database import create_postgresql_engine
from src.domain.task import StepNotFoundError, TaskCompletionControlledByStepsError
from src.services.task_service import TaskNotFoundError


def create_app(database_url: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_postgresql_engine(database_url)
        try:
            application.state.session_factory = sessionmaker(bind=engine)
            yield
        finally:
            engine.dispose()

    application = FastAPI(title="Todo List", lifespan=lifespan)
    application.include_router(router)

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
