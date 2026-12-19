import base64
import binascii
import json
from datetime import UTC, datetime

from app.modules.reporting.exceptions import ReportingCursorInvalid
from app.modules.reporting.models import ReportingEvent, ReportingLog


def encode_cursor(event: ReportingEvent | ReportingLog) -> str:
    when = event.occurred_at
    if when.tzinfo is None:  # SQLite test engines store normalized UTC without an offset.
        when = when.replace(tzinfo=UTC)
    value = json.dumps([when.isoformat(), event.source, event.event_id], ensure_ascii=False, separators=(",", ":"))
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(raw: str) -> tuple[datetime, str, str]:
    try:
        if len(raw) > 2048:
            raise ValueError()
        value = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
        when, source, event_id = json.loads(value.decode("utf-8"))
        when = datetime.fromisoformat(when)
        if when.tzinfo is None or not isinstance(source, str) or not 1 <= len(source) <= 80:
            raise ValueError()
        if not isinstance(event_id, str) or not 1 <= len(event_id) <= 128:
            raise ValueError()
        return when.astimezone(UTC), source, event_id
    except (ValueError, TypeError, UnicodeError, binascii.Error, OverflowError):
        raise ReportingCursorInvalid() from None
