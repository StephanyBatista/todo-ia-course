from collections.abc import Iterator
from importlib import reload

import pytest
import sentry_sdk
from fastapi.testclient import TestClient
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import HttpTransport

from src.adapters.http import app as http_app


@pytest.fixture
def sentry_envelopes(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Envelope]]:
    envelopes: list[Envelope] = []

    def record_envelope(_transport: HttpTransport, envelope: Envelope) -> None:
        envelopes.append(envelope)

    monkeypatch.setattr(HttpTransport, "capture_envelope", record_envelope)
    monkeypatch.setenv("SENTRY_DSN", "https://synthetic-key@sentry.example.invalid/1")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    scope = sentry_sdk.get_global_scope()
    previous_client = scope.get_client()
    previous_app = http_app.app
    try:
        yield envelopes
    finally:
        http_app.app = previous_app
        current_client = scope.get_client()
        if current_client is not previous_client:
            current_client.close()
            scope.set_client(previous_client)


def test_sentry_stays_inactive_without_dsn(
    sentry_envelopes: list[Envelope], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SENTRY_DSN", " ")

    response = TestClient(reload(http_app).app).get("/missing-route")

    assert response.status_code == 404
    assert not sentry_sdk.get_client().is_active()
    assert not sentry_envelopes


def test_legacy_sentry_debug_flag_does_not_expose_route(
    sentry_envelopes: list[Envelope], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TODO_SENTRY_DEBUG_ROUTE", "1")

    response = TestClient(reload(http_app).app, raise_server_exceptions=False).get("/sentry-debug")

    assert response.status_code == 404
    assert any(envelope.get_transaction_event() for envelope in sentry_envelopes)


async def _fail_request(_payload: dict[str, str]) -> None:
    raise RuntimeError("Synthetic test failure")


@pytest.mark.parametrize("sample_rate", ["1.0", "0.0"])
def test_sentry_reports_error_and_respects_trace_sampling(
    sentry_envelopes: list[Envelope], monkeypatch: pytest.MonkeyPatch, sample_rate: str
) -> None:
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", sample_rate)
    application = reload(http_app).app
    application.post("/synthetic-error")(_fail_request)
    client = TestClient(application, raise_server_exceptions=False)
    response = client.post(
        "/synthetic-error?input=synthetic-private-query",
        headers={
            "Authorization": "Bearer synthetic-private-token",
            "Cookie": "input=synthetic-private-cookie",
            "X-Private-Input": "synthetic-private-header",
        },
        json={"input": "synthetic-private-body"},
    )

    assert response.status_code == 500
    [error] = [event for envelope in sentry_envelopes if (event := envelope.get_event())]
    assert "exception" in error
    assert error["exception"]["values"][-1]["value"] == "Synthetic test failure"
    transactions = [
        event for envelope in sentry_envelopes if (event := envelope.get_transaction_event())
    ]
    if sample_rate == "1.0":
        [transaction] = transactions
        assert "transaction" in transaction
        assert "contexts" in error and "contexts" in transaction
        assert transaction["transaction"].endswith("/synthetic-error")
        assert (
            error["contexts"]["trace"]["trace_id"] == transaction["contexts"]["trace"]["trace_id"]
        )
    else:
        assert not transactions
    assert all(b"synthetic-private-" not in envelope.serialize() for envelope in sentry_envelopes)


@pytest.mark.parametrize("sample_rate", ["invalid", "-0.01", "1.01", "nan"])
def test_sentry_rejects_invalid_trace_sampling(
    sentry_envelopes: list[Envelope], monkeypatch: pytest.MonkeyPatch, sample_rate: str
) -> None:
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", sample_rate)

    with pytest.raises(ValueError, match="SENTRY_TRACES_SAMPLE_RATE"):
        reload(http_app)

    assert not sentry_envelopes
