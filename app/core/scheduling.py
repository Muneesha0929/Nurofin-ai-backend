from datetime import datetime
from typing import Optional, Tuple
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload


def parse_time(time_str: str) -> datetime.time:
    """Parses a time string in HH:MM format (normalizes 24:00 to 00:00)."""
    norm = "00:00" if time_str == "24:00" else time_str
    return datetime.strptime(norm, "%H:%M").time()


def _to_minutes(time_str: str, is_end: bool = False) -> int:
    if time_str == "24:00":
        return 24 * 60
    t = parse_time(time_str)
    mins = t.hour * 60 + t.minute
    if is_end and mins == 0:
        return 24 * 60
    return mins


def is_overlapping(start1: str, end1: str, start2: str, end2: str) -> bool:
    """
    Checks if two time intervals overlap.
    Standard exclusive-end condition: start1 < end2 AND end1 > start2.
    Handles 00:00 / 24:00 end-of-day cleanly.
    """
    if not start1 or not end1 or not start2 or not end2:
        return False

    s1 = _to_minutes(start1, is_end=False)
    e1 = _to_minutes(end1, is_end=True)
    s2 = _to_minutes(start2, is_end=False)
    e2 = _to_minutes(end2, is_end=True)

    return s1 < e2 and e1 > s2


def format_conflict(conflict_type: str, item_id: int, source: str, title: str, start_time: str, end_time: str, mask_title: bool = False):
    return {
        "type": conflict_type,
        "id": item_id,
        "source": source,
        "title": "Busy" if mask_title else title,
        "start_time": start_time,
        "end_time": end_time,
    }


STANDARD_ONE_HOUR_SLOTS: Tuple[Tuple[str, str], ...] = (
    ("09:00", "10:00"),
    ("10:00", "11:00"),
    ("11:00", "12:00"),
    ("12:00", "13:00"),
    ("13:00", "14:00"),
    ("14:00", "15:00"),
    ("15:00", "16:00"),
    ("16:00", "17:00"),
    ("17:00", "18:00"),
    ("18:00", "19:00"),
    ("19:00", "20:00"),
    ("20:00", "21:00"),
    ("21:00", "22:00"),
    ("22:00", "23:00"),
    ("23:00", "00:00"),
)


def _normalize_hhmm(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip()
    if len(s) >= 5 and ":" in s:
        hhmm = s[:5]
        try:
            parse_time(hhmm)
            return "00:00" if hhmm == "24:00" else hhmm
        except ValueError:
            return None
    return None


def _add_one_hour(start_hhmm: str) -> str:
    h, m = map(int, start_hhmm.split(":"))
    if h >= 23:
        return f"00:{m:02d}"
    return f"{h + 1:02d}:{m:02d}"


async def _collect_occupied_slots(
    db: AsyncSession,
    user_id: int,
    day_str: str,
    exclude_task_id: Optional[int] = None,
) -> list[Tuple[str, str]]:
    from sqlalchemy import and_
    from app.models.task import Task, TaskStatusEnum
    from app.models.meeting import Meeting, MeetingStatusEnum
    from app.models.issue import Issue, IssueAssignmentStatusEnum, IssueStatusEnum
    from app.models.user import User
    from app.services.cos_access import cos_today

    occupied: list[Tuple[str, str]] = []
    is_today = day_str == cos_today().isoformat()

    date_match = [
        Task.scheduled_date == day_str,
        Task.scheduled_date.like(f"{day_str}%"),
        and_(Task.scheduled_date.is_(None), Task.deadline.like(f"{day_str}%")),
    ]
    if is_today:
        date_match.append(and_(Task.scheduled_date.is_(None), Task.deadline.is_(None)))

    task_q = select(Task).filter(
        Task.is_deleted == False,
        or_(
            Task.assigned_to_id == user_id,
            and_(Task.assigned_to_id.is_(None), Task.assigned_by_id == user_id),
        ),
        Task.status != TaskStatusEnum.completed,
        or_(*date_match),
    )
    if exclude_task_id:
        task_q = task_q.filter(Task.id != exclude_task_id)
    task_rows = (await db.execute(task_q)).scalars().all()
    for t in task_rows:
        st = _normalize_hhmm(t.scheduled_start_time)
        et = _normalize_hhmm(t.scheduled_end_time)
        if st and not et:
            et = _add_one_hour(st)
        if st and et:
            occupied.append((st, et))

    meeting_rows = (
        await db.execute(
            select(Meeting)
            .options(selectinload(Meeting.participant_entries))
            .filter(
                Meeting.is_deleted == False,
                Meeting.date == day_str,
                Meeting.status.notin_([MeetingStatusEnum.cancelled, MeetingStatusEnum.completed]),
            )
        )
    ).scalars().all()
    for m in meeting_rows:
        is_member = m.owner_id == user_id or any(
            p.user_id == user_id and (getattr(p.status, "value", p.status) != "declined")
            for p in (m.participant_entries or [])
        )
        if not is_member:
            continue
        st = _normalize_hhmm(getattr(m, "start_time", None))
        et = _normalize_hhmm(getattr(m, "end_time", None))
        if st and not et:
            et = _add_one_hour(st)
        if st and et:
            occupied.append((st, et))

    issue_rows = (
        await db.execute(
            select(Issue).filter(
                Issue.is_deleted == False,
                Issue.assigned_user_id == user_id,
                Issue.assignment_status == IssueAssignmentStatusEnum.accepted,
                Issue.status.notin_([IssueStatusEnum.resolved, IssueStatusEnum.closed]),
                or_(
                    Issue.scheduled_date == day_str,
                    and_(Issue.scheduled_date.is_(None), Issue.deadline.like(f"{day_str}%")),
                ),
            )
        )
    ).scalars().all()
    for iss in issue_rows:
        st = _normalize_hhmm(getattr(iss, "scheduled_start_time", None))
        et = _normalize_hhmm(getattr(iss, "scheduled_end_time", None))
        if st and not et:
            et = _add_one_hour(st)
        if st and et:
            occupied.append((st, et))

    try:
        user_row = (await db.execute(select(User).filter(User.id == user_id))).scalars().first()
        if user_row and user_row.google_access_token and user_row.google_refresh_token:
            import asyncio
            import pytz
            from app.services.google_calendar import fetch_calendar_events
            time_min = datetime.fromisoformat(day_str + "T00:00:00+00:00")
            time_max = datetime.fromisoformat(day_str + "T23:59:59+00:00")
            tz_kolkata = pytz.timezone("Asia/Kolkata")
            g_items = await asyncio.wait_for(
                asyncio.to_thread(fetch_calendar_events, user_row, time_min, time_max),
                timeout=3.0,
            )
            for item in g_items:
                if item.get("transparency") == "transparent":
                    continue
                st_dt = (item.get("start") or {}).get("dateTime")
                et_dt = (item.get("end") or {}).get("dateTime")
                if st_dt and et_dt:
                    bs = datetime.fromisoformat(st_dt.replace("Z", "+00:00")).astimezone(tz_kolkata)
                    be = datetime.fromisoformat(et_dt.replace("Z", "+00:00")).astimezone(tz_kolkata)
                    if bs.strftime("%Y-%m-%d") == day_str:
                        occupied.append((bs.strftime("%H:%M"), be.strftime("%H:%M")))
    except Exception:
        pass

    return occupied


async def find_next_free_slot(
    db: AsyncSession,
    user_id: Optional[int],
    target_date: Optional[str],
    exclude_task_id: Optional[int] = None,
) -> Tuple[str, str]:
    """
    Find the first non-overlapping 1-hour slot (09:00..00:00) on target_date
    for user_id, skipping active scheduled tasks, meetings, issues, and Google events.
    """
    if not user_id or not target_date:
        return ("10:00", "11:00")

    day_str = str(target_date)[:10]
    occupied = await _collect_occupied_slots(db, user_id, day_str, exclude_task_id=exclude_task_id)

    for slot_start, slot_end in STANDARD_ONE_HOUR_SLOTS:
        if not any(is_overlapping(slot_start, slot_end, occ_s, occ_e) for occ_s, occ_e in occupied):
            return (slot_start, slot_end)

    return ("18:00", "19:00")


async def find_next_free_date_and_slot(
    db: AsyncSession,
    user_id: Optional[int],
    target_date: Optional[str],
    exclude_task_id: Optional[int] = None,
) -> Tuple[str, str, str]:
    """
    Clamps target_date to >= today, then finds the first non-overlapping 1-hour slot,
    advancing to subsequent working days (skipping Sundays) if target_date is completely full.
    """
    from datetime import timedelta
    from app.services.cos_access import cos_today

    today_d = cos_today()
    today_str = today_d.isoformat()
    raw = str(target_date)[:10] if target_date else ""
    try:
        base_d = datetime.strptime(raw, "%Y-%m-%d").date() if raw else today_d
    except ValueError:
        base_d = today_d
    if base_d < today_d:
        base_d = today_d
    if base_d.weekday() == 6:
        base_d = base_d + timedelta(days=1)

    if not user_id:
        return (base_d.isoformat(), "09:00", "10:00")

    check_d = base_d
    for _ in range(7):
        if check_d.weekday() == 6:
            check_d = check_d + timedelta(days=1)
            continue
        day_str = check_d.isoformat()
        occupied = await _collect_occupied_slots(db, user_id, day_str, exclude_task_id=exclude_task_id)
        for slot_start, slot_end in STANDARD_ONE_HOUR_SLOTS:
            if not any(is_overlapping(slot_start, slot_end, occ_s, occ_e) for occ_s, occ_e in occupied):
                return (day_str, slot_start, slot_end)
        check_d = check_d + timedelta(days=1)

    return (base_d.isoformat() if base_d.isoformat() >= today_str else today_str, "18:00", "19:00")
