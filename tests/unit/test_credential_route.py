import sys
from collections.abc import Iterator

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException
from starlette.types import Message, Receive, Scope, Send

from src.adapters.http.auth_routes import CredentialRoute


@pytest.fixture
def credential_route_app() -> FastAPI:
    router = APIRouter(route_class=CredentialRoute)

    @router.post("/credentials")
    def reject_request(_payload: dict[str, object]) -> None:
        raise HTTPException(400, detail="Other bad request.", headers={"X-Error": "bad-request"})

    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def credential_route_client(credential_route_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(credential_route_app) as client:
        yield client


def test_credential_route_sanitizes_json_encoding_error(
    credential_route_client: TestClient,
) -> None:
    marker = b"synthetic-credential-marker"
    response = credential_route_client.post(
        "/credentials",
        content=b'{"password":"' + marker + b'\xff"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid credentials payload."}
    assert marker not in response.content


@pytest.mark.parametrize("limit", ["nesting", "integer-digits"])
def test_credential_route_sanitizes_json_parser_limit_errors(
    credential_route_client: TestClient, limit: str
) -> None:
    if limit == "nesting":
        # CPython 3.14's JSON decoder uses a C stack limit, not sys.getrecursionlimit().
        depth = 1_000_000
        value = "[" * depth + "0" + "]" * depth
    else:
        value = "1" * (sys.get_int_max_str_digits() + 1)
    marker = "synthetic-credential-marker"
    content = f'{{"password":"{marker}","extra":{value}}}'
    response = credential_route_client.post(
        "/credentials", content=content, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid credentials payload."}


def test_credential_route_leaves_body_read_errors_as_400(credential_route_app: FastAPI) -> None:
    async def app_with_body_read_error(scope: Scope, _receive: Receive, send: Send) -> None:
        async def fail_to_receive_body() -> Message:
            raise ValueError("Synthetic body read failure")

        await credential_route_app(scope, fail_to_receive_body, send)

    response = TestClient(app_with_body_read_error).post("/credentials", json={})

    assert response.status_code == 400


def test_credential_route_preserves_unrelated_http_400(credential_route_client: TestClient) -> None:
    response = credential_route_client.post("/credentials", json={"password": "synthetic-password"})

    assert response.status_code == 400
    assert response.json() == {"detail": "Other bad request."}
    assert response.headers["x-error"] == "bad-request"
