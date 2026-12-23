from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from src.adapters.http.attachment_cleanup import try_cleanup
from src.adapters.http.dependencies import get_session
from src.adapters.http.schemas import StepUpdate, TaskCreate, TaskResponse, TaskUpdate
from src.adapters.http.task_auth import TaskRoute, get_current_user_id
from src.adapters.persistence.task_repository import SqlAlchemyTaskRepository
from src.domain.task import Task
from src.services.task_service import TaskService

router = APIRouter(prefix="/tasks", tags=["tasks"], route_class=TaskRoute)


def get_task_service(
    session: Annotated[Session, Depends(get_session)],
    user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> TaskService:
    return TaskService(SqlAlchemyTaskRepository(session, owner_id=user_id))


Service = Annotated[TaskService, Depends(get_task_service)]
NOT_FOUND: dict[int | str, dict[str, str]] = {404: {"description": "Task not found"}}


@router.post("", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskCreate, service: Service, response: Response) -> Task:
    task = service.create(
        title=payload.title,
        step_titles=[step.title for step in payload.steps],
        due_at=payload.due_at,
    )
    response.headers["Location"] = f"/tasks/{task.id}"
    return task


@router.get("", response_model=list[TaskResponse])
def list_tasks(service: Service) -> list[Task]:
    return service.list_all()


@router.get("/{task_id}", response_model=TaskResponse, responses=NOT_FOUND)
def get_task(task_id: UUID, service: Service) -> Task:
    return service.get(task_id)


@router.patch(
    "/{task_id}",
    response_model=TaskResponse,
    responses={**NOT_FOUND, 409: {"description": "Task completion is controlled by its steps"}},
)
def update_task(task_id: UUID, payload: TaskUpdate, service: Service) -> Task:
    return service.update(
        task_id,
        title=payload.title,
        completed=payload.completed,
        due_at=payload.due_at if "due_at" in payload.model_fields_set else ...,
    )


@router.patch(
    "/{task_id}/steps/{step_id}",
    response_model=TaskResponse,
    responses={404: {"description": "Task or step not found"}},
)
def update_step(task_id: UUID, step_id: UUID, payload: StepUpdate, service: Service) -> Task:
    return service.update_step(task_id, step_id, completed=payload.completed)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
def delete_task(task_id: UUID, service: Service, request: Request) -> Response:
    attachment_ids = service.delete(task_id)
    try_cleanup(request.app.state.attachment_outbox, task_id, attachment_ids)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
