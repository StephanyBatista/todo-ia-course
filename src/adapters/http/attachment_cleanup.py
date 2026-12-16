import logging
from uuid import UUID

import anyio
from fastapi.concurrency import run_in_threadpool

from src.adapters.persistence.attachment_outbox import AttachmentOutbox

CLEANUP_INTERVAL = 30.0
logger = logging.getLogger(__name__)


def try_cleanup(
    outbox: AttachmentOutbox, task_id: UUID | None = None, attachment_id: UUID | None = None
) -> None:
    try:
        if task_id is None:
            outbox.drain()
        else:
            outbox.drain_deleted(task_id, attachment_id)
    except Exception:  # noqa: BLE001
        # The deletion is already committed. The durable intent remains for another pass.
        logger.warning("Attachment cleanup failed; will retry.")


async def run_cleanup(outbox: AttachmentOutbox) -> None:
    while True:
        await anyio.sleep(CLEANUP_INTERVAL)
        await run_in_threadpool(try_cleanup, outbox)
