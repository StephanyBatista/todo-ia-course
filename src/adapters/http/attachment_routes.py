from collections.abc import Callable, Coroutine
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy.orm import Session

from src.adapters.http.attachment_cleanup import try_cleanup
from src.adapters.http.attachment_upload import read_uploads
from src.adapters.http.dependencies import get_session
from src.adapters.http.task_auth import ProtectedTaskRoute, get_current_user_id
from src.adapters.persistence.attachment_repository import SqlAlchemyAttachmentRepository
from src.domain.attachment import (
    Attachment,
    AttachmentCountLimitError,
    AttachmentSizeLimitError,
    InvalidAttachmentError,
)
from src.services.attachment_service import AttachmentService, AttachmentStorageError, Upload


class AttachmentRoute(ProtectedTaskRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle_request = super().get_route_handler()

        async def handle_attachment(request: Request) -> Response:
            try:
                return await handle_request(request)
            except InvalidAttachmentError, RequestValidationError:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, str(InvalidAttachmentError())
                ) from None
            except AttachmentCountLimitError as error:
                raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
            except AttachmentSizeLimitError as error:
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(error)) from None
            except AttachmentStorageError as error:
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from None

        return handle_attachment


router = APIRouter(
    prefix="/tasks/{task_id}/attachments", tags=["attachments"], route_class=AttachmentRoute
)


def get_attachment_service(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> AttachmentService:
    repository = SqlAlchemyAttachmentRepository(session, owner_id=user_id)
    return AttachmentService(repository, request.app.state.object_store)


Service = Annotated[AttachmentService, Depends(get_attachment_service)]


@router.post("", status_code=status.HTTP_201_CREATED)
def upload_attachments(
    task_id: UUID, service: Service, files: Annotated[list[Upload], Depends(read_uploads)]
) -> list[Attachment]:
    return service.upload(task_id, files)


@router.get("")
def list_attachments(task_id: UUID, service: Service) -> list[Attachment]:
    return service.list_all(task_id)


@router.get("/{attachment_id}")
def download_attachment(task_id: UUID, attachment_id: UUID, service: Service) -> Response:
    item, content = service.download(task_id, attachment_id)
    return Response(
        content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(item.name, safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_attachment(
    task_id: UUID, attachment_id: UUID, service: Service, request: Request
) -> Response:
    service.delete(task_id, attachment_id)
    try_cleanup(request.app.state.attachment_outbox, task_id, (attachment_id,))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
