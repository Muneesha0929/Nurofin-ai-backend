"""Time in one place. Storage is UTC; "today" is a day in India (Asia/Kolkata).

Tests freeze time with `clock.freeze(datetime)`; production never calls it.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
_frozen: datetime | None = None


def now() -> datetime:
    """Current time, timezone-aware UTC."""
    return _frozen if _frozen is not None else datetime.now(timezone.utc)


def today() -> date:
    return now().astimezone(IST).date()


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """[start, end) of an Indian day, in UTC."""
    start = datetime.combine(day, time.min, tzinfo=IST)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def ist_day(ts: datetime) -> date:
    return ts.astimezone(IST).date()


def freeze(ts: datetime | None) -> None:
    """Tests only."""
    global _frozen
    if ts is not None and ts.tzinfo is None:
        raise ValueError("freeze() needs a timezone-aware datetime")
    _frozen = ts
