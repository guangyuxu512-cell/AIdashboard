"""In-process sources have no network token and cannot be spoofed via the public API."""
import asyncio
import logging

from .database import get_reporting_factory
from .exceptions import ReportingConflict
from .log_service import BUDGET, LogService

logger = logging.getLogger("app.modules.reporting.retention")


def submit_local(event):
    with get_reporting_factory()() as session:
        try:
            ack = LogService(session).local(event)
        except ReportingConflict:
            return 409, None
    return (200 if ack.duplicate else 201), ack.event_id


def _prune():
    with get_reporting_factory()() as session:
        return LogService(session).cleanup()


async def prune_forever():
    while True:
        try:
            n, size = await asyncio.to_thread(_prune)
            if size is not None and size >= BUDGET * 0.8:
                logger.warning("reporting log storage above soft budget threshold")
            await asyncio.sleep(2 if n == 500 else 3600)
        except Exception:
            logger.warning("reporting log retention deferred")
            await asyncio.sleep(300)
