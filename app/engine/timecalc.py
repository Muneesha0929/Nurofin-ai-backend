"""Time rules. Pure functions, no database, fully tested.

  * Worked time for a person on a day = the UNION of their sessions clipped to that Indian day.
    Two tasks running together for an hour count as 1 hour, not 2.
  * Time taken on a task = the plain sum of its sessions (each person's time counts).
  * An open session counts up to `now`. Sessions are never closed automatically.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable

from app.engine import clock

Interval = tuple[datetime, datetime]


def clip(start: datetime, end: datetime | None, lo: datetime, hi: datetime, now: datetime) -> Interval | None:
    end = end or now
    s, e = max(start, lo), min(end, hi, now)
    return (s, e) if e > s else None


def union_minutes(intervals: Iterable[Interval]) -> int:
    """Total minutes covered by the intervals, overlaps counted once."""
    total = 0.0
    cur_s = cur_e = None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
        elif e > cur_e:
            cur_e = e
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    return int(total // 60)


def worked_minutes_on(day: date, sessions: Iterable[tuple[datetime, datetime | None]], now: datetime | None = None) -> int:
    lo, hi = clock.day_bounds(day)
    now = now or clock.now()
    parts = [c for s, e in sessions if (c := clip(s, e, lo, hi, now))]
    return union_minutes(parts)


def taken_minutes(sessions: Iterable[tuple[datetime, datetime | None]], now: datetime | None = None) -> int:
    now = now or clock.now()
    total = 0.0
    for s, e in sessions:
        end = min(e or now, now)
        if end > s:
            total += (end - s).total_seconds()
    return int(total // 60)


def worked_by_day(sessions: Iterable[tuple[datetime, datetime | None]], days: list[date], now: datetime | None = None) -> dict[date, int]:
    """Worked minutes for each day, in one pass: each session is cut at Indian midnights first."""
    now = now or clock.now()
    wanted = set(days)
    pieces: dict[date, list[Interval]] = {d: [] for d in days}
    for s, e in sessions:
        end = min(e or now, now)
        day = clock.ist_day(s)
        while True:
            lo, hi = clock.day_bounds(day)
            if lo >= end:
                break
            if day in wanted and (c := clip(s, end, lo, hi, now)):
                pieces[day].append(c)
            day = day + timedelta(days=1)
    return {d: union_minutes(p) for d, p in pieces.items()}
