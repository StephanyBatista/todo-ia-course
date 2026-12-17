import os
from contextlib import closing
from io import BytesIO
from typing import Any, BinaryIO
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from urllib3.exceptions import SSLError

from src.domain.attachment import MAX_ATTACHMENT_SIZE
from src.services.attachment_service import AttachmentStorageError

_COMPOSE_ENDPOINT = "http://127.0.0.1:9000"
# Botocore can pass through TLS read errors and raise RuntimeError on expired credential refresh.
_SDK_ERRORS = (BotoCoreError, ClientError, OSError, SSLError, RuntimeError)


def _object_key(key: UUID) -> str:
    return f"attachments/{key}"


class S3ObjectStore:
    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def close(self) -> None:
        self._client.close()

    def put(self, key: UUID, stream: BinaryIO) -> None:
        try:
            self._client.put_object(Bucket=self._bucket, Key=_object_key(key), Body=stream)
        except _SDK_ERRORS:
            raise AttachmentStorageError() from None

    def get(self, key: UUID) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=_object_key(key))
            with closing(response["Body"]) as body:
                # Botocore validates the checksum on the first empty sized read.
                buffer = BytesIO()
                while buffer.tell() <= MAX_ATTACHMENT_SIZE:
                    chunk = body.read(MAX_ATTACHMENT_SIZE + 1 - buffer.tell())
                    if not chunk:
                        break
                    buffer.write(chunk)
                payload = buffer.getvalue()
        except (ValueError, *_SDK_ERRORS):  # Includes malformed base64 checksum headers.
            raise AttachmentStorageError() from None
        if len(payload) > MAX_ATTACHMENT_SIZE or len(payload) != response.get(
            "ContentLength", len(payload)
        ):
            raise AttachmentStorageError()
        return payload

    def delete(self, key: UUID) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=_object_key(key))
        except _SDK_ERRORS:
            raise AttachmentStorageError() from None


def _required_setting(name: str) -> str:
    value = os.getenv(name)
    if not value or not value.strip():
        raise ValueError(f"{name} is required.")
    return value


def _configured_client(endpoint: str | None) -> tuple[Any, str]:
    bucket = _required_setting("TODO_S3_BUCKET")
    region = _required_setting("TODO_S3_REGION")
    minio_options = {}
    config = Config(
        connect_timeout=3,
        read_timeout=10,
        retries={"mode": "standard", "total_max_attempts": 3},
        ignore_configured_endpoint_urls=True,
    )
    if endpoint:
        minio_options = {
            "endpoint_url": endpoint,
            "aws_access_key_id": _required_setting("TODO_S3_ACCESS_KEY_ID"),
            "aws_secret_access_key": _required_setting("TODO_S3_SECRET_ACCESS_KEY"),
        }
        config = config.merge(Config(s3={"addressing_style": "path"}, proxies={}))
    elif os.getenv("TODO_S3_ACCESS_KEY_ID") or os.getenv("TODO_S3_SECRET_ACCESS_KEY"):
        raise ValueError("TODO_S3_ENDPOINT_URL is required when using MinIO credentials.")
    try:
        return boto3.client("s3", region_name=region, config=config, **minio_options), bucket
    except (ValueError, *_SDK_ERRORS):
        raise AttachmentStorageError() from None


def create_s3_store() -> S3ObjectStore:
    client, bucket = _configured_client(os.getenv("TODO_S3_ENDPOINT_URL"))
    return S3ObjectStore(client, bucket)


def initialize_local_bucket() -> None:
    endpoint = os.getenv("TODO_S3_ENDPOINT_URL")
    if endpoint != _COMPOSE_ENDPOINT:
        raise ValueError("Storage bootstrap requires the local Compose endpoint.")
    client, bucket = _configured_client(endpoint)
    try:
        with closing(client):
            try:
                client.head_bucket(Bucket=bucket)
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "404":
                    raise
            else:
                return
            client.create_bucket(Bucket=bucket)
    except _SDK_ERRORS:
        raise AttachmentStorageError() from None
