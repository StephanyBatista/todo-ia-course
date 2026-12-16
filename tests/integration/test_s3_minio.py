from io import BytesIO
from typing import Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

import pytest

from src.adapters.storage.s3 import S3ObjectStore


def test_private_roundtrip(s3_client: Any, bucket_name: str, object_store: S3ObjectStore) -> None:
    key = uuid4()
    payload = b"private file\x00\xff"
    object_store.put(key, BytesIO(payload))

    assert object_store.get(key) == payload
    object_key = f"attachments/{key}"
    assert s3_client.get_object(Bucket=bucket_name, Key=object_key)["Body"].read() == payload
    endpoint = s3_client.meta.endpoint_url
    with pytest.raises(HTTPError) as exc:
        build_opener(ProxyHandler({})).open(f"{endpoint}/{bucket_name}/{object_key}", timeout=5)
    with exc.value as response:
        assert response.code == 403

    object_store.delete(key)
    object_store.delete(key)
    assert s3_client.list_objects_v2(Bucket=bucket_name)["KeyCount"] == 0
