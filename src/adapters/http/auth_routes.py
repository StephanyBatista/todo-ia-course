from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from src.adapters.http.auth_schemas import LoginRequest, LoginResponse, UserCreate, UserResponse
from src.adapters.http.dependencies import get_session
from src.adapters.persistence.user_repository import SqlAlchemyUserRepository
from src.services.auth_service import AuthService, DuplicateEmailError, InvalidCredentialsError


def _invalid_credentials_payload() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Invalid credentials payload."
    )


class _CredentialRequest(Request):
    async def json(self) -> Any:
        # Keep failures reading the body outside the JSON decoding error handler.
        await self.body()
        try:
            return await super().json()
        except ValueError, RecursionError:
            raise _invalid_credentials_payload() from None


class CredentialRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle_request = super().get_route_handler()

        async def handle_credentials(request: Request) -> Response:
            try:
                return await handle_request(_CredentialRequest(request.scope, request.receive))
            except RequestValidationError:
                raise _invalid_credentials_payload() from None

        return handle_credentials


router = APIRouter(route_class=CredentialRoute, tags=["auth"])


def get_auth_service(
    request: Request, session: Annotated[Session, Depends(get_session)]
) -> AuthService:
    return AuthService(
        SqlAlchemyUserRepository(session),
        request.app.state.password_hasher,
        request.app.state.dummy_hash,
    )


Service = Annotated[AuthService, Depends(get_auth_service)]


@router.post("/users", status_code=status.HTTP_201_CREATED)
def register_user(payload: UserCreate, service: Service) -> UserResponse:
    try:
        user = service.register(email=payload.email, password=payload.password.get_secret_value())
    except DuplicateEmailError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from None
    return UserResponse(id=user.id, email=user.email)


@router.post("/login")
def login(
    payload: LoginRequest, service: Service, request: Request, response: Response
) -> LoginResponse:
    try:
        user = service.login(email=payload.email, password=payload.password.get_secret_value())
    except InvalidCredentialsError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(access_token=request.app.state.jwt_codec.issue(user.id))
