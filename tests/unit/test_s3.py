import traceback
from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4

import pytest
from botocore.httpchecksum import Crc32Checksum, StreamingChecksumBody
from botocore.response import StreamingBody
from urllib3.exceptions import SSLError

from src.adapters.storage.s3 import S3ObjectStore, create_s3_store, initialize_local_bucket
from src.services.attachment_service import AttachmentStorageError

BUCKET = "todo-unit-test"
LOCAL_ENDPOINT = "http://127.0.0.1:9000"
LOCAL_CREDENTIALS = {
    "TODO_S3_ACCESS_KEY_ID": "synthetic-access-id",
    "TODO_S3_SECRET_ACCESS_KEY": "synthetic-secret-key",
}
SDK_DETAIL = "http://storage.test/private-key synthetic-secret-key"


@pytest.fixture
def s3_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("TODO_S3_ENDPOINT_URL", *LOCAL_CREDENTIALS):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TODO_S3_BUCKET", BUCKET)
    monkeypatch.setenv("TODO_S3_REGION", "us-east-1")


@pytest.mark.usefixtures("s3_env")
@pytest.mark.parametrize("local", [False, True], ids=["aws", "minio"])
def test_s3_configuration(monkeypatch: pytest.MonkeyPatch, local: bool) -> None:
    endpoint = "http://127.0.0.1:12345"
    if local:
        monkeypatch.setenv("TODO_S3_ENDPOINT_URL", endpoint)
        for key, value in LOCAL_CREDENTIALS.items():
            monkeypatch.setenv(key, value)
    sdk = Mock()
    client = Mock(return_value=sdk)
    monkeypatch.setattr("boto3.client", client)

    store = create_s3_store()
    sdk.create_bucket.assert_not_called()
    key = uuid4()
    store.delete(key)
    sdk.delete_object.assert_called_once_with(Bucket=BUCKET, Key=f"attachments/{key}")
    assert client.call_args.args == ("s3",)
    kwargs = client.call_args.kwargs
    assert kwargs["region_name"] == "us-east-1"
    config = kwargs["config"]
    assert config.ignore_configured_endpoint_urls is True
    assert 0 < config.connect_timeout < 60
    assert 0 < config.read_timeout < 60
    assert 0 < config.retries["total_max_attempts"] <= 4
    if local:
        assert kwargs["endpoint_url"] == endpoint
        assert kwargs["aws_access_key_id"] == LOCAL_CREDENTIALS["TODO_S3_ACCESS_KEY_ID"]
        assert kwargs["aws_secret_access_key"] == LOCAL_CREDENTIALS["TODO_S3_SECRET_ACCESS_KEY"]
        assert config.s3["addressing_style"] == "path"
        assert config.proxies == {}
    else:
        for setting in ("endpoint_url", "aws_access_key_id", "aws_secret_access_key"):
            assert setting not in kwargs


@pytest.mark.usefixtures("s3_env")
@pytest.mark.parametrize(
    "endpoint,missing",
    [
        (None, "TODO_S3_BUCKET"),
        (None, "TODO_S3_REGION"),
        (None, "TODO_S3_ENDPOINT_URL"),
        (LOCAL_ENDPOINT, "TODO_S3_ACCESS_KEY_ID"),
        (LOCAL_ENDPOINT, "TODO_S3_SECRET_ACCESS_KEY"),
    ],
)
def test_s3_configuration_requires_explicit_settings(
    monkeypatch: pytest.MonkeyPatch, endpoint: str | None, missing: str
) -> None:
    if endpoint:
        monkeypatch.setenv("TODO_S3_ENDPOINT_URL", endpoint)
    if endpoint or missing == "TODO_S3_ENDPOINT_URL":
        for key, value in LOCAL_CREDENTIALS.items():
            monkeypatch.setenv(key, value)
    monkeypatch.delenv(missing, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "inherited-access-id")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "inherited-secret-key")
    client = Mock(side_effect=AssertionError("SDK must not be called with incomplete settings"))
    monkeypatch.setattr("boto3.client", client)

    with pytest.raises(ValueError, match=missing):
        create_s3_store()


@pytest.mark.usefixtures("s3_env")
def test_s3_client_creation_error_is_generic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("boto3.client", Mock(side_effect=ValueError(SDK_DETAIL)))

    with pytest.raises(AttachmentStorageError) as exc:
        create_s3_store()

    assert SDK_DETAIL not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize("operation", ["put", "get", "delete"])
def test_s3_errors(operation: str) -> None:
    from botocore.exceptions import ClientError

    error = ClientError({"Error": {"Code": "InternalError", "Message": SDK_DETAIL}}, operation)
    sdk = Mock()
    getattr(sdk, f"{operation}_object").side_effect = error
    store = S3ObjectStore(sdk, BUCKET)
    args = (BytesIO(b"payload"),) if operation == "put" else ()

    with pytest.raises(AttachmentStorageError) as exc:
        getattr(store, operation)(uuid4(), *args)

    assert str(exc.value) == "Attachment storage is unavailable."
    assert SDK_DETAIL not in "".join(traceback.format_exception(exc.value))


def test_s3_delete_translates_expired_role_refresh() -> None:
    detail = "Credentials were refreshed, but the refreshed credentials are still expired."
    sdk = Mock()
    sdk.delete_object.side_effect = RuntimeError(detail)

    with pytest.raises(AttachmentStorageError) as exc:
        S3ObjectStore(sdk, BUCKET).delete(uuid4())

    assert str(exc.value) == "Attachment storage is unavailable."
    assert detail not in "".join(traceback.format_exception(exc.value))


class DownloadBody(BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        assert size is not None and 0 < size <= 10_000_001 - self.tell()
        return super().read(size)


@pytest.mark.parametrize(
    "size,content_length,valid",
    [(0, 0, True), (10_000_000, 10_000_000, True), (10_000_001, 10_000_001, False), (6, 7, False)],
    ids=["empty", "maximum", "oversized", "truncated"],
)
def test_s3_get_is_bounded_and_closes_body(size: int, content_length: int, valid: bool) -> None:
    payload = b"x" * size
    key = uuid4()
    body = DownloadBody(payload)
    sdk = Mock()
    sdk.get_object.return_value = {"Body": body, "ContentLength": content_length}
    store = S3ObjectStore(sdk, BUCKET)

    if valid:
        assert store.get(key) == payload
    else:
        with pytest.raises(AttachmentStorageError):
            store.get(key)
    assert body.closed


@pytest.mark.parametrize(
    "checksum,valid",
    [("y/Q5Jg==", True), ("AAAAAA==", False), ("AAAAAA", False)],
    ids=["matching", "mismatched", "malformed"],
)
def test_s3_get_verifies_checksum_before_returning_bytes(checksum: str, valid: bool) -> None:
    raw_body = BytesIO(b"123456789")
    body = StreamingChecksumBody(raw_body, 9, Crc32Checksum(), checksum)
    sdk = Mock()
    sdk.get_object.return_value = {"Body": body, "ContentLength": 9}
    store = S3ObjectStore(sdk, BUCKET)

    if valid:
        assert store.get(uuid4()) == b"123456789"
    else:
        with pytest.raises(AttachmentStorageError) as exc:
            store.get(uuid4())
        assert str(exc.value) == "Attachment storage is unavailable."
        assert checksum not in "".join(traceback.format_exception(exc.value))
    assert raw_body.closed


@pytest.mark.parametrize("error_type", [OSError, SSLError], ids=["io", "tls"])
def test_s3_get_closes_body_on_read_failure(error_type: type[Exception]) -> None:
    class BrokenBody(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise error_type(SDK_DETAIL)

    raw_body = BrokenBody(b"payload")
    sdk = Mock()
    sdk.get_object.return_value = {"Body": StreamingBody(raw_body, 7), "ContentLength": 7}

    with pytest.raises(AttachmentStorageError) as exc:
        S3ObjectStore(sdk, BUCKET).get(uuid4())

    assert str(exc.value) == "Attachment storage is unavailable."
    formatted = "".join(traceback.format_exception(exc.value))
    assert all(detail not in formatted for detail in SDK_DETAIL.split())
    assert raw_body.closed


@pytest.mark.usefixtures("s3_env")
@pytest.mark.parametrize("endpoint", [None, "https://storage.test", "http://localhost:9000"])
def test_initialize_local_bucket_refuses_non_compose_endpoint(
    monkeypatch: pytest.MonkeyPatch, endpoint: str | None
) -> None:
    if endpoint:
        monkeypatch.setenv("TODO_S3_ENDPOINT_URL", endpoint)
    client = Mock(side_effect=AssertionError("SDK must not be called for a non-Compose endpoint"))
    monkeypatch.setattr("boto3.client", client)

    with pytest.raises(ValueError, match="local"):
        initialize_local_bucket()


@pytest.mark.usefixtures("s3_env")
@pytest.mark.parametrize("head_error", [None, "404", "403"], ids=["exists", "missing", "denied"])
def test_initialize_local_bucket_creates_only_when_missing(
    monkeypatch: pytest.MonkeyPatch, head_error: str | None
) -> None:
    from botocore.exceptions import ClientError

    monkeypatch.setenv("TODO_S3_ENDPOINT_URL", LOCAL_ENDPOINT)
    for key, value in LOCAL_CREDENTIALS.items():
        monkeypatch.setenv(key, value)
    sdk = Mock()
    if head_error:
        sdk.head_bucket.side_effect = ClientError(
            {"Error": {"Code": head_error, "Message": SDK_DETAIL}}, "HeadBucket"
        )
    monkeypatch.setattr("boto3.client", Mock(return_value=sdk))

    if head_error == "403":
        with pytest.raises(AttachmentStorageError):
            initialize_local_bucket()
    else:
        initialize_local_bucket()

    sdk.head_bucket.assert_called_once_with(Bucket=BUCKET)
    if head_error == "404":
        sdk.create_bucket.assert_called_once_with(Bucket=BUCKET)
    else:
        sdk.create_bucket.assert_not_called()
