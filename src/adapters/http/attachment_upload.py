import tempfile
from collections.abc import AsyncIterator
from contextlib import ExitStack
from typing import BinaryIO, cast

import anyio
from fastapi import HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from python_multipart import MultipartParser
from python_multipart.exceptions import FormParserError

from src.domain.attachment import (
    MAX_ATTACHMENT_SIZE,
    MAX_ATTACHMENTS_PER_TASK,
    AttachmentCountLimitError,
    AttachmentSizeLimitError,
    InvalidAttachmentError,
)
from src.services.attachment_service import Upload

_MAX_BODY_SIZE = MAX_ATTACHMENTS_PER_TASK * MAX_ATTACHMENT_SIZE + 65_536


def _parameter_segments(header: bytes) -> list[bytes]:
    # Split only on semicolons outside quoted strings. Inside a quoted string a
    # backslash escapes the next byte, including a quote or another backslash.
    segments: list[bytes] = []
    segment = bytearray()
    in_quotes = False
    escaped = False
    for byte in header:
        if escaped:
            segment.append(byte)
            escaped = False
        elif in_quotes and byte == 0x5C:  # backslash
            segment.append(byte)
            escaped = True
        elif byte == 0x22:  # double quote
            segment.append(byte)
            in_quotes = not in_quotes
        elif byte == 0x3B and not in_quotes:  # semicolon
            segments.append(bytes(segment))
            segment.clear()
        else:
            segment.append(byte)
    if escaped or in_quotes:
        raise InvalidAttachmentError()
    segments.append(bytes(segment))
    return segments


def _unquote(value: bytes) -> bytes:
    value = value.strip()
    if len(value) >= 2 and value.startswith(b'"') and value.endswith(b'"'):
        value = value[1:-1]
        unquoted = bytearray()
        escaped = False
        for byte in value:
            if escaped:
                unquoted.append(byte)
                escaped = False
            elif byte == 0x5C:
                escaped = True
            else:
                unquoted.append(byte)
        if escaped:
            raise InvalidAttachmentError()
        return bytes(unquoted)
    return value


def _parse_header(header: bytes) -> tuple[bytes, dict[bytes, bytes]]:
    # parse_options_header keeps only the last value of each key. Parse the same
    # quote-aware segments for validation and extraction.
    segments = _parameter_segments(header)
    main_value = segments[0].strip().lower()
    options: dict[bytes, bytes] = {}
    for segment in segments[1:]:
        key, separator, value = segment.partition(b"=")
        key = key.strip().lower()
        if key in options:
            raise InvalidAttachmentError()
        options[key] = _unquote(value.strip()) if separator else b""
    return main_value, options


def _parameter_names(header: bytes) -> list[bytes]:
    return [
        segment.partition(b"=")[0].strip().lower() for segment in _parameter_segments(header)[1:]
    ]


class _MultipartUploads:
    def __init__(self, files: ExitStack) -> None:
        self.files = files
        self.uploads: list[Upload] = []
        self.complete = False
        self.field = bytearray()
        self.value = bytearray()
        self.disposition: bytes | None = None

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self.field.extend(data[start:end])

    def header_value(self, data: bytes, start: int, end: int) -> None:
        self.value.extend(data[start:end])

    def header_end(self) -> None:
        if self.field.lower() == b"content-disposition":
            if self.disposition is not None:
                raise InvalidAttachmentError()
            self.disposition = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def start_file(self) -> None:
        if len(self.uploads) >= MAX_ATTACHMENTS_PER_TASK:
            raise AttachmentCountLimitError()
        if self.disposition is None:
            raise InvalidAttachmentError()
        # Reject Windows paths before the filename is normalized.
        if b"\\" in self.disposition.replace(b'\\"', b""):
            raise InvalidAttachmentError()
        keys = _parameter_names(self.disposition)
        if keys.count(b"name") != 1 or keys.count(b"filename") != 1:
            raise InvalidAttachmentError()
        disposition, options = _parse_header(self.disposition)
        if (
            disposition != b"form-data"
            or options.get(b"name") != b"files"
            or b"filename" not in options
        ):
            raise InvalidAttachmentError()
        self.disposition = None
        self.name = options[b"filename"].decode("utf-8")
        self.stream = self.files.enter_context(
            tempfile.SpooledTemporaryFile(max_size=1_048_576)  # noqa: SIM115 - owned by ExitStack
        )

    def write(self, data: bytes, start: int, end: int) -> None:
        if self.stream.tell() + end - start > MAX_ATTACHMENT_SIZE:
            raise AttachmentSizeLimitError()
        self.stream.write(data[start:end])

    def finish_file(self) -> None:
        size = self.stream.tell()
        self.stream.seek(0)
        self.uploads.append(Upload(self.name, size, cast(BinaryIO, self.stream)))

    def finish(self) -> None:
        self.complete = True

    async def parse(self, request: Request) -> list[Upload]:
        content_types = request.headers.getlist("content-type")
        if len(content_types) != 1:
            raise InvalidAttachmentError()
        content_type = content_types[0].encode("latin-1")
        if _parameter_names(content_type).count(b"boundary") != 1:
            raise InvalidAttachmentError()
        media_type, options = _parse_header(content_type)
        if media_type != b"multipart/form-data" or not options.get(b"boundary"):
            raise InvalidAttachmentError()
        parser = MultipartParser(
            options[b"boundary"],
            {
                "on_header_field": self.header_field,
                "on_header_value": self.header_value,
                "on_header_end": self.header_end,
                "on_headers_finished": self.start_file,
                "on_part_data": self.write,
                "on_part_end": self.finish_file,
                "on_end": self.finish,
            },
        )
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > _MAX_BODY_SIZE:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    f"The request cannot exceed {_MAX_BODY_SIZE} bytes.",
                )
            await run_in_threadpool(parser.write, chunk)
        parser.finalize()
        # finalize() alone does not reject a missing closing boundary.
        if not self.complete or not self.uploads:
            raise InvalidAttachmentError()
        return self.uploads


async def read_uploads(request: Request) -> AsyncIterator[list[Upload]]:
    files = ExitStack()
    try:
        try:
            uploads = await _MultipartUploads(files).parse(request)
        except FormParserError, UnicodeError:
            raise InvalidAttachmentError() from None
        yield uploads
    finally:
        with anyio.CancelScope(shield=True):
            await run_in_threadpool(files.close)
