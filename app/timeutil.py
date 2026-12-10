"""Timestamp helpers. All event timestamps look like 2026-12-10T22:30:00+06:00."""
import re
from datetime import datetime, timedelta, timezone

DHAKA = timezone(timedelta(hours=6))
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_ts(value):
    """Return epoch seconds (int) or None if the value is not a valid timestamp."""
    if not isinstance(value, str) or not _TS_RE.match(value):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return int(dt.timestamp())


def parse_date(value):
    """Return a date object for YYYY-MM-DD, or None."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def dhaka_hour(epoch):
    return datetime.fromtimestamp(epoch, DHAKA).hour


def dhaka_date(epoch):
    return datetime.fromtimestamp(epoch, DHAKA).date()


def hour_bucket(epoch):
    """Identifier of the Dhaka clock hour the epoch falls in (Dhaka is a whole-hour offset)."""
    return epoch // 3600
