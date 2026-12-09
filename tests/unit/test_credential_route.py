from collections.abc import Iterator

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from src.adapters.http.auth_routes import CredentialRoute


@pytest.fixture
def credential_route_client() -> Iterator[TestClient]:
    router = APIRouter(route_class=CredentialRoute)

    @router.post("/credentials")
    def reject_request(_payload: dict[str, str]) -> None:
        raise HTTPException(400, detail="Other bad request.", headers={"X-Error": "bad-request"})

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client


def test_credential_route_sanitizes_json_encoding_error(credential_route_client: TestClient) -> None:
    marker = b"synthetic-credential-marker"
    response = credential_route_client.post(
        "/credentials",
        content=b'{"password":"' + marker + b'\xff"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid credentials payload."}
    assert marker not in response.content


def test_credential_route_preserves_unrelated_http_400(credential_route_client: TestClient) -> None:
    response = credential_route_client.post("/credentials", json={"password": "synthetic-password"})

    assert response.status_code == 400
    assert response.json() == {"detail": "Other bad request."}
    assert response.headers["x-error"] == "bad-request"
