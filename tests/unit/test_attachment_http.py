import asyncio
import tempfile
from collections.abc import Iterable, Sequence
from contextlib import asynccontextmanager
from threading import Event, get_ident
from typing import Any
from uuid import UUID

import anyio
import pytest
from anyio.lowlevel import checkpoint
from fastapi import HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import Message

from src.adapters.http import attachment_cleanup
from src.adapters.http.attachment_upload import read_uploads
from src.adapters.persistence.attachment_outbox import AttachmentOutbox
from src.domain.attachment import AttachmentSizeLimitError, InvalidAttachmentError
from src.services.attachment_service import Upload
from tests.unit.test_attachment_service import InMemoryObjectStore

PART = b'--part\r\nContent-Disposition: form-data; name="files"; filename="caf\xc3\xa9"\r\n\r\n'
END = b"\r\n--part--\r\n"


def request_for(
    chunks: Iterable[bytes], content_type: bytes = b"multipart/form-data; boundary=part"
) -> Request:
    stream = iter(chunks)

    async def receive() -> Message:
        data = next(stream, b"")
        return {"type": "http.request", "body": data, "more_body": bool(data)}

    headers = [(b"content-type", content_type)]
    return Request({"type": "http", "headers": headers}, receive)


def test_chunked_and_unsafe_names(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tempfile.SpooledTemporaryFile[bytes]] = []
    spool = tempfile.SpooledTemporaryFile

    def track(*args: Any, **kwargs: Any) -> tempfile.SpooledTemporaryFile[bytes]:
        file = spool(*args, **kwargs)
        opened.append(file)
        return file

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", track)

    async def check() -> None:
        body = PART + b"\x00\xff" + END
        chunks = (bytes([byte]) for byte in body)
        async with asynccontextmanager(read_uploads)(request_for(chunks)) as uploads:
            [item] = uploads
            assert (item.name, item.size, item.stream.read()) == ("café", 2, b"\x00\xff")
        assert item.stream.closed

        # The final part is incomplete: the first part must not be published either.
        truncated = [PART, b"first\r\n", PART, b"last", END[:-4]]
        with pytest.raises(InvalidAttachmentError):
            await anext(read_uploads(request_for(truncated)))
        assert len(opened) == 3 and all(file.closed for file in opened)

        oversized = [PART, *([b"a" * 1_000_000] * 10), b"a", END]
        with pytest.raises(AttachmentSizeLimitError):
            await anext(read_uploads(request_for(oversized)))
        assert opened[-1].closed

        windows_path = PART.replace(b"caf\xc3\xa9", b"C:\\private\\file")
        with pytest.raises(InvalidAttachmentError):
            await anext(read_uploads(request_for([windows_path, END])))

    asyncio.run(check())


def test_disposition_parameters_must_be_unique_outside_quotes() -> None:
    async def check() -> None:
        quoted = PART.replace(b"caf\xc3\xa9", b"a; filename=b; name=c")
        async with asynccontextmanager(read_uploads)(request_for([quoted, END])) as uploads:
            assert uploads[0].name == "a; filename=b; name=c"

        duplicate = quoted.replace(b"filename=", b'FileName = "../private"; filename=', 1)
        with pytest.raises(InvalidAttachmentError):
            async with asynccontextmanager(read_uploads)(request_for([duplicate, END])):
                pytest.fail("Accepted a duplicate filename parameter")

    asyncio.run(check())


def test_boundary_must_be_unique_outside_quotes() -> None:
    async def check() -> None:
        quoted = b'multipart/form-data; note="a; boundary=other"; boundary="part"'
        async with asynccontextmanager(read_uploads)(request_for([PART, END], quoted)) as uploads:
            assert uploads[0].name == "café"

        duplicate = b"multipart/form-data; boundary=other; boundary=part"
        with pytest.raises(InvalidAttachmentError):
            await anext(read_uploads(request_for([PART, END], duplicate)))

        escaped_backslash = rb'multipart/form-data; boundary=part; note="a\\"'
        async with asynccontextmanager(read_uploads)(
            request_for([PART, END], escaped_backslash)
        ) as uploads:
            assert uploads[0].name == "café"

        duplicate_after_escaped_backslash = (
            rb'multipart/form-data; boundary=part; note="a\\"; '
            rb'boundary=other; extra="b\\"'
        )
        with pytest.raises(InvalidAttachmentError):
            await anext(read_uploads(request_for([PART, END], duplicate_after_escaped_backslash)))

    asyncio.run(check())


def test_total_limit_counts_envelope_and_stops_reading() -> None:
    def chunks() -> Iterable[bytes]:
        data = b"x" * 1_000_000
        for i in range(10):
            yield PART if not i else b"\r\n" + PART
            for _ in range(10):
                yield data
        yield END
        yield b" " * 65_536
        pytest.fail("Request stream consumed past total size limit")

    async def check() -> None:
        with pytest.raises(HTTPException) as exc:
            await anext(read_uploads(request_for(chunks())))
        assert exc.value.status_code == 413
        assert exc.value.detail == "The request cannot exceed 100065536 bytes."

    asyncio.run(check())


def test_cleanup_retries_in_a_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread = get_ident()
    recovered = Event()

    class TransientOutbox(AttachmentOutbox):
        attempts = 0

        def drain(
            self, task_id: UUID | None = None, *, only_ids: Sequence[UUID] | None = None
        ) -> int:
            self.attempts += 1
            if self.attempts == 1:
                raise SQLAlchemyError("private transient error")
            if get_ident() != loop_thread:
                recovered.set()
            return 0

    async def check() -> None:
        outbox = TransientOutbox(lambda: pytest.fail("unexpected DB call"), InMemoryObjectStore())
        monkeypatch.setattr(attachment_cleanup, "CLEANUP_INTERVAL", 0.01)
        worker = asyncio.create_task(attachment_cleanup.run_cleanup(outbox))
        try:
            assert await asyncio.to_thread(recovered.wait, 2)
        finally:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker

    asyncio.run(check())


def test_cancellation_closes_temporary_files() -> None:
    async def check() -> None:
        request = request_for([PART, b"data", END])
        item: Upload | None = None
        with anyio.CancelScope() as scope:
            async with asynccontextmanager(read_uploads)(request) as uploads:
                [item] = uploads
                scope.cancel()
                await checkpoint()
        assert item is not None and item.stream.closed

    asyncio.run(check())
