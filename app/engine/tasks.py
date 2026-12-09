"""Every change to a task. Each public function is ONE transaction that:
  checks the policy -> changes rows -> records ONE event (+ pg_notify) -> commits -> returns the task.

Callers never commit for us and never write the task table themselves.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import clock, events, policy, snapshot
from app.engine.errors import Conflict, Forbidden, Invalid, NotFound
from app.engine.policy import Actor

MAX_SESSION = timedelta(hours=16)
MIN_REASON = 3


# --------------------------------------------------------------------------- helpers

def _naive_utc(ts: datetime) -> datetime:
    """v1 tables store naive UTC timestamps."""
    return ts.astimezone(timezone.utc).replace(tzinfo=None)


def _reason(text: str | None, what: str) -> str:
    text = (text or "").strip()
    if len(text) < MIN_REASON:
        raise Invalid(f"Please add a short reason for {what}.", field="reason")
    return text[:500]


def _priority(value) -> int | None:
    if value in (None, ""):
        return None
    v = str(value).upper().lstrip("P")
    if v not in ("1", "2", "3"):
        raise Invalid("Priority must be P1, P2 or P3.", field="priority")
    return int(v)


def _aware(ts: datetime, field: str) -> datetime:
    if ts.tzinfo is None:
        raise Invalid("Times must include a timezone (e.g. 2026-12-09T09:00:00+05:30).", field=field)
    return ts


async def _begin(db: AsyncSession) -> None:
    await events.mark_engine_write(db)


async def _finish(db: AsyncSession, task_id: int) -> dict:
    row = (await snapshot.by_ids(db, [task_id]))[task_id]
    await db.commit()
    return snapshot.public(row)


async def _locked(db: AsyncSession, actor: Actor, code: str, *, edit: bool = True) -> dict:
    task = await snapshot.by_code(db, code, for_update=True)
    if not task or task["is_deleted"] or not policy.can_view(actor, task):
        raise NotFound(f"No task {code}.")
    if edit and not policy.can_edit(actor, task):
        raise Forbidden("You can't change this task.")
    return task


async def _check_version(db: AsyncSession, task: dict, version: int | None) -> None:
    if version is not None and int(version) != task["version"]:
        latest = (await snapshot.by_ids(db, [task["id"]]))[task["id"]]
        raise Conflict("Someone changed this task just now. Here is the latest version.",
                       task=snapshot.public(latest))


async def _update(db: AsyncSession, task_id: int, values: dict) -> None:
    values = {**values, "updated_at": _naive_utc(clock.now())}
    sets = ", ".join(f"{k} = :{k}" for k in values)
    await db.execute(sa.text(f"UPDATE task SET {sets}, version = version + 1 WHERE id = :_id"),
                     {**values, "_id": task_id})


def _scope(before: dict, after: dict | None = None) -> dict:
    rows = [before] + ([after] if after else [])
    return {
        "depts": [r.get("dept_id") for r in rows],
        "users": [r.get(k) for r in rows for k in ("owner_id", "assigned_by_id")],
    }


async def _event(db, actor, type_, task: dict, data: dict | None = None, after: dict | None = None) -> None:
    # open team: everyone who could see the task before this change hears about it (the bus then sends
    # the task, or "drop it" if they can no longer see it). Private tasks: only the people involved.
    everyone = policy.open_team() and not task.get("is_private")
    await events.record(db, actor, type_, "task", task["id"], data=data or {}, everyone=everyone, **_scope(task, after))


async def _close_sessions(db: AsyncSession, task_id: int, at: datetime, user_id: int | None = None) -> int:
    sql = ("UPDATE cos_work_session SET ended_at = GREATEST(:at, started_at + interval '1 minute') "
           "WHERE task_id = :t AND ended_at IS NULL AND NOT is_deleted")
    params: dict[str, Any] = {"at": at, "t": task_id}
    if user_id is not None:
        sql += " AND user_id = :u"
        params["u"] = user_id
    return (await db.execute(sa.text(sql), params)).rowcount


async def _user_exists(db: AsyncSession, user_id: int) -> bool:
    return bool((await db.execute(sa.text(
        'SELECT 1 FROM "user" WHERE id = :u AND COALESCE(is_active, true) AND NOT COALESCE(is_deleted, false)'
    ), {"u": user_id})).first())


def _hhmm(v, field: str):
    if v in (None, ""):
        return None
    if isinstance(v, time):
        return v
    try:
        h, m = str(v).strip()[:5].split(":")
        return time(int(h), int(m))
    except (ValueError, TypeError):
        raise Invalid("Times look like 09:30.", field=field)


def _slot(start, end, estimate: int | None = None) -> dict:
    """A time slot on the day. No end: the estimate (or an hour). End must come after start."""
    s, e = _hhmm(start, "plan_start"), _hhmm(end, "plan_end")
    if s is None:
        if e is not None:
            raise Invalid("A slot needs a start time.", field="plan_start")
        return {"pstart": None, "pend": None}
    if e is None:
        mins = min(max(int(estimate or 60), 15), 12 * 60)
        e = (datetime.combine(date.today(), s) + timedelta(minutes=mins)).time()
        if e <= s:
            e = time(23, 59)
    if e <= s:
        raise Invalid("The slot has to end after it starts.", field="plan_end")
    return {"pstart": s, "pend": e}


async def _link(db: AsyncSession, actor: Actor, task_id: int, objective_id: int | None) -> None:
    """Put a task under an objective (or take it out). Like main: one objective per task, and every
    link takes the next number from the objective, so PROD-1.2.4 is never handed out twice."""
    if objective_id is None:
        await db.execute(sa.text("UPDATE cos_objective_task SET is_deleted = true, updated_at = now() "
                                 "WHERE task_id = :t AND NOT COALESCE(is_deleted, false)"), {"t": task_id})
        return
    seq = (await db.execute(sa.text(
        "UPDATE cos_objective SET next_child_seq = next_child_seq + 1 WHERE id = :o RETURNING next_child_seq - 1"
    ), {"o": objective_id})).scalar()
    await db.execute(sa.text("""
        INSERT INTO cos_objective_task (objective_id, task_id, linked_by_id, seq, created_at, updated_at, is_deleted)
        VALUES (:o, :t, :me, :seq, now(), now(), false)
        ON CONFLICT (task_id) DO UPDATE SET objective_id = :o, linked_by_id = :me, seq = :seq,
               updated_at = now(), is_deleted = false
    """), {"o": objective_id, "t": task_id, "me": actor.id, "seq": seq})


# --------------------------------------------------------------------------- create

async def create(db: AsyncSession, actor: Actor, data: dict, *, came_up: bool = False, commit: bool = True) -> dict:
    title = (data.get("title") or "").strip()
    if not title:
        raise Invalid("A task needs a title.", field="title")
    key = (data.get("client_key") or "").strip() or None
    if key:
        existing = (await db.execute(sa.text("SELECT code FROM task WHERE idempotency_key = :k"), {"k": key})).first()
        if existing:
            return await get(db, actor, existing[0])

    objective = None
    if data.get("objective_id"):
        objective = (await db.execute(sa.text(
            "SELECT id, department_id FROM cos_objective WHERE id = :o AND NOT COALESCE(is_deleted, false)"
        ), {"o": int(data["objective_id"])})).mappings().first()
        if not objective:
            raise Invalid("That objective doesn't exist any more.", field="objective_id")
    dept_id = data.get("dept_id") or (objective["department_id"] if objective else None)

    owner_id = data.get("owner_id")
    if not owner_id and dept_id and dept_id not in actor.member_of:
        # put straight into another department: it lands with that department's head
        owner_id = (await db.execute(sa.text("SELECT hod_id FROM cos_department WHERE id = :d"), {"d": dept_id})).scalar()
    owner_id = owner_id or actor.id
    if not policy.can_assign_to(actor, owner_id):
        raise Forbidden("You can't give tasks to that person.")
    if owner_id != actor.id and not await _user_exists(db, owner_id):
        raise Invalid("That person isn't active.", field="owner_id")

    level = _priority(data.get("priority"))
    if level is not None and not policy.can_prioritise_for(actor, owner_id):
        raise Forbidden("Priorities are set by Sir or the department head.")
    sir = {"cp": None, "cp_at": None, "cp_by": None, "pfrom": None}
    if level is not None and actor.is_director:
        sir.update(cp=f"P{level}", cp_at=_naive_utc(clock.now()), cp_by=actor.id)

    parent_id = None
    if data.get("parent_code"):
        parent = await snapshot.by_code(db, data["parent_code"])
        if not parent or not policy.can_view(actor, parent):
            raise Invalid("Parent task not found.", field="parent_code")
        parent_id = parent["id"]
        # a subtask carries its parent's priority (and Sir's lock) unless it was given a higher one
        if parent["priority_level"] and (level is None or level > parent["priority_level"]):
            prow = (await db.execute(sa.text(
                "SELECT priority_level, ceo_priority, ceo_priority_set_at, ceo_priority_set_by_id, priority_from_objective, "
                "COALESCE(priority_from, id) AS root FROM task WHERE id = :i"), {"i": parent_id})).mappings().first()
            if not prow["priority_from_objective"]:  # an objective's mark reaches the subtask on its own
                level = prow["priority_level"]
                sir.update(cp=prow["ceo_priority"], cp_at=prow["ceo_priority_set_at"],
                           cp_by=prow["ceo_priority_set_by_id"], pfrom=prow["root"])

    await _begin(db)
    now = _naive_utc(clock.now())
    try:
        row = (await db.execute(sa.text("""
            INSERT INTO task (title, description, owner_id, assigned_by_id, state, plan_date, begin_date, due_date,
                              estimate_minutes, priority_level, parent_id, idempotency_key, came_up, sort_key,
                              source, progress, priority, pushed_to_next_day, is_pinned, ceo_warned,
                              ceo_priority, ceo_priority_set_at, ceo_priority_set_by_id, priority_from, is_private,
                              plan_start, plan_end, created_at, updated_at, is_deleted)
            VALUES (:title, :description, :owner, :me, :state, :plan, :begin, :due,
                    :est, :prio, :parent, :key, :came_up, :sort,
                    'cos2', 0, 'medium', false, false, false,
                    :cp, :cp_at, :cp_by, :pfrom, :private, :pstart, :pend, :now, :now, false)
            RETURNING id, owner_id, assigned_by_id, dept_id, is_private
        """), {
            "title": title[:300], "description": data.get("description"), "owner": owner_id, "me": actor.id,
            "state": data.get("state", "not_started"), "plan": data.get("plan_date"), "begin": data.get("start_date"),
            "due": data.get("due_date"), "est": data.get("estimate_minutes"), "prio": level,
            "private": bool(data.get("private")), **sir, **_slot(data.get("plan_start"), data.get("plan_end"), data.get("estimate_minutes")),
            "parent": parent_id, "key": key, "came_up": came_up, "sort": data.get("sort_key"), "now": now,
        })).mappings().first()
    except IntegrityError:
        await db.rollback()
        if key:  # two identical requests raced; the other one won
            existing = (await db.execute(sa.text("SELECT code FROM task WHERE idempotency_key = :k"), {"k": key})).first()
            if existing:
                return await get(db, actor, existing[0])
        raise
    if objective:
        await _link(db, actor, row["id"], objective["id"])
    await _event(db, actor, "task.created", dict(row), {"came_up": came_up})
    if not commit:
        return dict(row)
    return await _finish(db, row["id"])


async def get(db: AsyncSession, actor: Actor, code: str) -> dict:
    task = await snapshot.by_code(db, code)
    if not task or task["is_deleted"] or not policy.can_view(actor, task):
        raise NotFound(f"No task {code}.")
    return snapshot.public((await snapshot.by_ids(db, [task["id"]]))[task["id"]])


# --------------------------------------------------------------------------- edit

EDITABLE = {"title", "description", "plan_date", "start_date", "due_date", "estimate_minutes", "sort_key"}
COLUMN = {"start_date": "begin_date"}


async def update(db: AsyncSession, actor: Actor, code: str, version: int | None, changes: dict,
                 reason: str | None = None) -> dict:
    if "priority" in changes:
        raise Invalid("Priority has its own action: POST /tasks/{code}/priority.", field="priority")
    unknown = set(changes) - EDITABLE
    if unknown:
        raise Invalid(f"Can't change {', '.join(sorted(unknown))} here.")
    task = await _locked(db, actor, code)
    await _check_version(db, task, version)
    full = (await db.execute(sa.text(
        "SELECT title, description, plan_date, begin_date, due_date, estimate_minutes, priority_level, sort_key "
        "FROM task WHERE id = :i"), {"i": task["id"]})).mappings().first()

    values: dict[str, Any] = {}
    diff: dict[str, list] = {}
    for field, new in changes.items():
        col = COLUMN.get(field, field)
        if field == "title":
            new = (new or "").strip()[:300]
            if not new:
                raise Invalid("A task needs a title.", field="title")
        old = full[col]
        if old != new:
            values[col] = new
            diff[field] = [old, new]
    if not values:
        return await get(db, actor, code)

    today = clock.today()
    data: dict[str, Any] = {"changes": diff}
    moved = False
    if "due_date" in values and full["due_date"] is not None:
        data["reason"] = _reason(reason, "moving the expected completion date")
    if "plan_date" in values and task["state"] != "completed":
        old_plan, new_plan = full["plan_date"], values["plan_date"]
        if old_plan is not None and old_plan <= today and (new_plan is None or new_plan > old_plan):
            # it was planned for today (or earlier) and is being pushed later: that's a move, it needs a reason
            data["reason"] = _reason(reason, "moving it to another day")
            values.update(moved_from=old_plan, moved_reason=data["reason"])
            moved = True
    await _begin(db)
    sets = ", ".join(f"{k} = :{k}" for k in values)
    await db.execute(sa.text(
        f"UPDATE task SET {sets}, updated_at = :_now, version = version + 1"
        f"{', move_count = move_count + 1' if moved else ''} WHERE id = :_id"
    ), {**values, "_now": _naive_utc(clock.now()), "_id": task["id"]})
    await _event(db, actor, "task.moved" if moved else "task.updated", task, data)
    return await _finish(db, task["id"])


async def delete(db: AsyncSession, actor: Actor, code: str, reason: str | None = None) -> dict:
    task = await _locked(db, actor, code)
    if not policy.can_delete(actor, task):
        raise Forbidden("Only the owner, whoever created it, their HOD or the Director can remove a task.")
    await _begin(db)
    await _close_sessions(db, task["id"], clock.now())
    await _update(db, task["id"], {"is_deleted": True})
    await _event(db, actor, "task.deleted", task, {"reason": (reason or "").strip() or None})
    row = (await snapshot.by_ids(db, [task["id"]]))[task["id"]]
    await db.commit()
    return snapshot.public(row)


# --------------------------------------------------------------------------- timer and status

async def start(db: AsyncSession, actor: Actor, code: str) -> dict:
    task = await _locked(db, actor, code)
    if task["state"] == "completed":
        raise Invalid("This task is completed. Reopen it first.")
    open_ = (await db.execute(sa.text(
        "SELECT 1 FROM cos_work_session WHERE task_id = :t AND user_id = :u AND ended_at IS NULL AND NOT is_deleted"
    ), {"t": task["id"], "u": actor.id})).first()
    if open_:
        return await get(db, actor, code)  # already running: pressing ▶ twice is harmless
    now, today = clock.now(), clock.today()
    await _begin(db)
    await db.execute(sa.text(
        "INSERT INTO cos_work_session (task_id, user_id, started_at, source) VALUES (:t, :u, :now, 'timer')"
    ), {"t": task["id"], "u": actor.id, "now": now})
    values: dict[str, Any] = {"state": "in_progress", "moved_reason": None, "moved_from": None}
    if task["begin_date"] is None:
        values["begin_date"] = today
    if task["plan_date"] is None or task["plan_date"] > today:
        values["plan_date"] = today
    await _update(db, task["id"], values)
    await _event(db, actor, "task.started", task)
    return await _finish(db, task["id"])


async def pause(db: AsyncSession, actor: Actor, code: str) -> dict:
    task = await _locked(db, actor, code)
    if task["state"] == "completed":
        raise Invalid("This task is already completed.")
    await _begin(db)
    await _close_sessions(db, task["id"], clock.now(), actor.id)
    others = (await db.execute(sa.text(
        "SELECT count(*) FROM cos_work_session WHERE task_id = :t AND ended_at IS NULL AND NOT is_deleted"
    ), {"t": task["id"]})).scalar()
    if not others:
        await _update(db, task["id"], {"state": "paused"})
    else:
        await _update(db, task["id"], {})
    await _event(db, actor, "task.paused", task, {"others_running": int(others)})
    return await _finish(db, task["id"])


async def complete(db: AsyncSession, actor: Actor, code: str, at: datetime | None = None) -> dict:
    task = await _locked(db, actor, code)
    if task["state"] == "completed":
        return await get(db, actor, code)
    now = clock.now()
    when = min(_aware(at, "at"), now) if at else now
    await _begin(db)
    await _close_sessions(db, task["id"], when)
    await _update(db, task["id"], {"state": "completed", "completed_at": when, "blocked": False,
                                   "blocked_reason": None, "blocked_at": None})
    await _event(db, actor, "task.completed", task)
    return await _finish(db, task["id"])


async def reopen(db: AsyncSession, actor: Actor, code: str, reason: str | None = None) -> dict:
    task = await _locked(db, actor, code)
    if task["state"] != "completed":
        return await get(db, actor, code)
    await _begin(db)
    await _update(db, task["id"], {"state": "in_progress", "completed_at": None})
    await _event(db, actor, "task.reopened", task, {"reason": (reason or "").strip() or None})
    return await _finish(db, task["id"])


async def set_state(db: AsyncSession, actor: Actor, code: str, state: str) -> dict:
    """The status dropdown in the Sheet. Same rules as the buttons."""
    if state == "in_progress":
        task = await snapshot.by_code(db, code)
        if task and task["state"] == "completed":
            return await reopen(db, actor, code)
        return await start(db, actor, code)
    if state == "paused":
        return await pause(db, actor, code)
    if state == "completed":
        return await complete(db, actor, code)
    if state == "not_started":
        task = await _locked(db, actor, code)
        has_time = (await db.execute(sa.text(
            "SELECT 1 FROM cos_work_session WHERE task_id = :t AND NOT is_deleted LIMIT 1"), {"t": task["id"]})).first()
        if has_time:
            raise Invalid("Time has been logged on this task, so it can't go back to Not started.")
        await _begin(db)
        await _update(db, task["id"], {"state": "not_started", "completed_at": None})
        await _event(db, actor, "task.updated", task, {"changes": {"state": [task["state"], "not_started"]}})
        return await _finish(db, task["id"])
    raise Invalid("Unknown status.", field="state")


# --------------------------------------------------------------------------- reasons: move, hand over, block

async def move(db: AsyncSession, actor: Actor, code: str, to: date | None, reason: str | None) -> dict:
    task = await _locked(db, actor, code)
    if task["state"] == "completed":
        raise Invalid("This task is already completed.")
    why = _reason(reason, "moving it")
    if to == task["plan_date"]:
        return await get(db, actor, code)
    await _begin(db)
    await db.execute(sa.text(
        "UPDATE task SET plan_date = :to, moved_from = :from, moved_reason = :why, move_count = move_count + 1, "
        "plan_start = CASE WHEN :to IS NULL THEN NULL ELSE plan_start END, "
        "plan_end = CASE WHEN :to IS NULL THEN NULL ELSE plan_end END, "
        "version = version + 1, updated_at = :now WHERE id = :i"
    ), {"to": to, "from": task["plan_date"], "why": why, "now": _naive_utc(clock.now()), "i": task["id"]})
    await _event(db, actor, "task.moved", task, {"from": task["plan_date"], "to": to, "reason": why})
    return await _finish(db, task["id"])


async def handover(db: AsyncSession, actor: Actor, code: str, to_user_id: int, reason: str | None) -> dict:
    task = await _locked(db, actor, code)
    why = _reason(reason, "handing it over")
    if to_user_id == task["owner_id"]:
        return await get(db, actor, code)
    if not policy.can_assign_to(actor, to_user_id):
        raise Forbidden("You can't hand tasks to that person.")
    if not await _user_exists(db, to_user_id):
        raise Invalid("That person isn't active.", field="to_user_id")
    await _begin(db)
    if task["owner_id"]:
        await _close_sessions(db, task["id"], clock.now(), task["owner_id"])
    await _update(db, task["id"], {"owner_id": to_user_id, "priority_ack_at": None})
    after = (await db.execute(sa.text("SELECT owner_id, assigned_by_id, dept_id FROM task WHERE id = :i"),
                              {"i": task["id"]})).mappings().first()
    await _event(db, actor, "task.handed_over", task,
                 {"from_user_id": task["owner_id"], "to_user_id": to_user_id, "reason": why}, after=dict(after))
    return await _finish(db, task["id"])


async def block(db: AsyncSession, actor: Actor, code: str, reason: str | None) -> dict:
    task = await _locked(db, actor, code)
    if task["state"] == "completed":
        raise Invalid("This task is already completed.")
    why = _reason(reason, "saying what you're stuck on")
    await _begin(db)
    await _update(db, task["id"], {"blocked": True, "blocked_reason": why, "blocked_at": clock.now()})
    await _event(db, actor, "task.blocked", task, {"reason": why})
    return await _finish(db, task["id"])


async def unblock(db: AsyncSession, actor: Actor, code: str, note: str | None = None) -> dict:
    task = await _locked(db, actor, code)
    if not task["blocked"]:
        return await get(db, actor, code)
    await _begin(db)
    await _update(db, task["id"], {"blocked": False, "blocked_reason": None, "blocked_at": None})
    await _event(db, actor, "task.unblocked", task, {"note": (note or "").strip() or None})
    return await _finish(db, task["id"])


# --------------------------------------------------------------------------- time corrections

def _check_span(start: datetime, end: datetime | None) -> None:
    now = clock.now()
    if start > now + timedelta(minutes=1):
        raise Invalid("A start time can't be in the future.", field="started_at")
    if end is not None:
        if end <= start:
            raise Invalid("The end must be after the start.", field="ended_at")
        if end > now + timedelta(minutes=1):
            raise Invalid("An end time can't be in the future.", field="ended_at")
        if end - start > MAX_SESSION:
            raise Invalid("One stretch of work can't be longer than 16 hours.", field="ended_at")


async def add_session(db: AsyncSession, actor: Actor, code: str, started_at: datetime, ended_at: datetime,
                      user_id: int | None = None, note: str | None = None) -> dict:
    """'I worked on it from 9 to 12.'"""
    task = await _locked(db, actor, code, edit=False)
    who = user_id or actor.id
    if not policy.can_edit_session(actor, who, task):
        raise Forbidden("You can't log time on this task.")
    _aware(started_at, "started_at")
    _aware(ended_at, "ended_at")
    _check_span(started_at, ended_at)
    await _begin(db)
    sid = (await db.execute(sa.text(
        "INSERT INTO cos_work_session (task_id, user_id, started_at, ended_at, source, note) "
        "VALUES (:t, :u, :s, :e, 'manual', :n) RETURNING id"
    ), {"t": task["id"], "u": who, "s": started_at, "e": ended_at, "n": (note or None)})).scalar()
    values: dict[str, Any] = {}
    if task["state"] == "not_started":
        values["state"] = "in_progress"
    day = clock.ist_day(started_at)
    if task["begin_date"] is None or task["begin_date"] > day:
        values["begin_date"] = day
    await _update(db, task["id"], values)
    await _event(db, actor, "session.added", task,
                 {"session_id": sid, "user_id": who, "started_at": started_at, "ended_at": ended_at})
    return await _finish(db, task["id"])


async def _session_for_write(db: AsyncSession, actor: Actor, session_id: int) -> tuple[dict, dict]:
    s = (await db.execute(sa.text(
        "SELECT s.id, s.task_id, s.user_id, s.started_at, s.ended_at, t.code FROM cos_work_session s "
        "JOIN task t ON t.id = s.task_id WHERE s.id = :i AND NOT s.is_deleted FOR UPDATE OF s"
    ), {"i": session_id})).mappings().first()
    if not s:
        raise NotFound("That time entry doesn't exist.")
    task = await _locked(db, actor, s["code"], edit=False)
    if not policy.can_edit_session(actor, s["user_id"], task):
        raise Forbidden("You can't change that time entry.")
    return dict(s), task


async def edit_session(db: AsyncSession, actor: Actor, session_id: int, started_at: datetime | None = None,
                       ended_at: datetime | None = None) -> dict:
    """Fix a forgotten timer ('I stopped at 6') or correct a time entry."""
    s, task = await _session_for_write(db, actor, session_id)
    start = _aware(started_at, "started_at") if started_at else s["started_at"]
    end = _aware(ended_at, "ended_at") if ended_at else s["ended_at"]
    _check_span(start, end)
    await _begin(db)
    await db.execute(sa.text("UPDATE cos_work_session SET started_at = :s, ended_at = :e WHERE id = :i"),
                     {"s": start, "e": end, "i": session_id})
    values: dict[str, Any] = {}
    if s["ended_at"] is None and end is not None and task["state"] == "in_progress":
        running = (await db.execute(sa.text(
            "SELECT count(*) FROM cos_work_session WHERE task_id = :t AND ended_at IS NULL AND NOT is_deleted"
        ), {"t": task["id"]})).scalar()
        if not running:
            values["state"] = "paused"
    await _update(db, task["id"], values)
    await _event(db, actor, "session.edited", task, {
        "session_id": session_id, "user_id": s["user_id"],
        "before": [s["started_at"], s["ended_at"]], "after": [start, end]})
    return await _finish(db, task["id"])


async def delete_session(db: AsyncSession, actor: Actor, session_id: int) -> dict:
    s, task = await _session_for_write(db, actor, session_id)
    await _begin(db)
    await db.execute(sa.text("UPDATE cos_work_session SET is_deleted = true WHERE id = :i"), {"i": session_id})
    await _update(db, task["id"], {})
    await _event(db, actor, "session.removed", task, {
        "session_id": session_id, "user_id": s["user_id"], "was": [s["started_at"], s["ended_at"]]})
    return await _finish(db, task["id"])


# --------------------------------------------------------------------------- comments and checklist

async def comment(db: AsyncSession, actor: Actor, code: str, text: str) -> dict:
    task = await _locked(db, actor, code, edit=False)
    body = (text or "").strip()
    if not body:
        raise Invalid("Write something first.", field="text")
    await _begin(db)
    now = _naive_utc(clock.now())
    cid = (await db.execute(sa.text(
        "INSERT INTO taskcomment (task_id, user_id, content, created_at, updated_at, is_deleted) "
        "VALUES (:t, :u, :c, :now, :now, false) RETURNING id"
    ), {"t": task["id"], "u": actor.id, "c": body[:5000], "now": now})).scalar()
    await _event(db, actor, "comment.added", task, {"comment_id": cid, "text": body[:5000]})
    return await _finish(db, task["id"])


async def checklist_add(db: AsyncSession, actor: Actor, code: str, title: str) -> dict:
    task = await _locked(db, actor, code)
    title = (title or "").strip()
    if not title:
        raise Invalid("Write the step first.", field="title")
    await _begin(db)
    now = _naive_utc(clock.now())
    item = (await db.execute(sa.text(
        "INSERT INTO taskchecklist (task_id, title, is_completed, sort_order, created_at, updated_at, is_deleted) "
        "VALUES (:t, :title, false, COALESCE((SELECT max(sort_order) + 1 FROM taskchecklist WHERE task_id = :t), 0), "
        ":now, :now, false) RETURNING id"
    ), {"t": task["id"], "title": title[:300], "now": now})).scalar()
    await _update(db, task["id"], {})
    await _event(db, actor, "checklist.added", task, {"item_id": item, "title": title[:300]})
    return await _finish(db, task["id"])


async def checklist_set(db: AsyncSession, actor: Actor, code: str, item_id: int, *, done: bool | None = None,
                        title: str | None = None, remove: bool = False) -> dict:
    task = await _locked(db, actor, code)
    item = (await db.execute(sa.text(
        "SELECT id, title, is_completed FROM taskchecklist WHERE id = :i AND task_id = :t AND NOT COALESCE(is_deleted, false)"
    ), {"i": item_id, "t": task["id"]})).mappings().first()
    if not item:
        raise NotFound("That step doesn't exist.")
    await _begin(db)
    now = _naive_utc(clock.now())
    if remove:
        await db.execute(sa.text("UPDATE taskchecklist SET is_deleted = true, updated_at = :now WHERE id = :i"),
                         {"i": item_id, "now": now})
        kind, data = "checklist.removed", {"item_id": item_id, "title": item["title"]}
    else:
        new_title = (title or "").strip()[:300] or item["title"]
        new_done = item["is_completed"] if done is None else bool(done)
        await db.execute(sa.text(
            "UPDATE taskchecklist SET title = :title, is_completed = :d, completed_by_id = :by, completed_at = :at, "
            "updated_at = :now WHERE id = :i"
        ), {"title": new_title, "d": new_done, "by": actor.id if new_done else None,
            "at": clock.now().isoformat() if new_done else None, "now": now, "i": item_id})
        kind, data = "checklist.updated", {"item_id": item_id, "title": new_title, "done": new_done}
    await _update(db, task["id"], {})
    await _event(db, actor, kind, task, data)
    return await _finish(db, task["id"])


# --------------------------------------------------------------------------- something came up

async def came_up(db: AsyncSession, actor: Actor, *, title: str, since: datetime, until: datetime | None = None,
                  move_codes: list[str] | None = None, priority: str | None = None,
                  client_key: str | None = None) -> dict:
    """Log an interruption in one step: create it, put its time on the clock, move what it pushed aside.
    All or nothing."""
    _aware(since, "since")
    if until is not None:
        _aware(until, "until")
    _check_span(since, until)
    if client_key:
        existing = (await db.execute(sa.text("SELECT code FROM task WHERE idempotency_key = :k"),
                                     {"k": client_key})).first()
        if existing:
            return {"task": await get(db, actor, existing[0]), "moved": []}

    today = clock.today()
    tomorrow = today + timedelta(days=1)
    to_move = []
    for code in dict.fromkeys(move_codes or []):
        t = await _locked(db, actor, code)
        if t["state"] == "completed":
            raise Invalid(f"{t['code']} is already completed.", field="move_codes")
        to_move.append(t)

    created = await create(db, actor, {
        "title": title, "plan_date": today, "start_date": clock.ist_day(since), "priority": priority,
        "client_key": client_key, "state": "completed" if until else "in_progress",
    }, came_up=True, commit=False)
    task_id = created["id"]
    await db.execute(sa.text(
        "INSERT INTO cos_work_session (task_id, user_id, started_at, ended_at, source) VALUES (:t, :u, :s, :e, 'came_up')"
    ), {"t": task_id, "u": actor.id, "s": since, "e": until})
    if until:
        await _update(db, task_id, {"completed_at": until})
    why = f"Moved for: {title.strip()}"[:500]
    for t in to_move:
        await db.execute(sa.text(
            "UPDATE task SET plan_date = :to, moved_from = :from, moved_reason = :why, move_count = move_count + 1, "
        "plan_start = CASE WHEN :to IS NULL THEN NULL ELSE plan_start END, "
        "plan_end = CASE WHEN :to IS NULL THEN NULL ELSE plan_end END, "
            "version = version + 1, updated_at = :now WHERE id = :i"
        ), {"to": tomorrow, "from": t["plan_date"], "why": why, "now": _naive_utc(clock.now()), "i": t["id"]})
        await _event(db, actor, "task.moved", t, {"from": t["plan_date"], "to": tomorrow, "reason": why,
                                                  "because_of": code})
    rows = await snapshot.by_ids(db, [task_id] + [t["id"] for t in to_move])
    await db.commit()
    return {"task": snapshot.public(rows[task_id]), "moved": [snapshot.public(rows[t["id"]]) for t in to_move]}


# --------------------------------------------------------------------------- pins

async def pin(db: AsyncSession, actor: Actor, kind: str, target_id: int, on: bool) -> dict:
    if kind not in ("user", "task"):
        raise Invalid("Pin a person or a task.")
    if on:
        await db.execute(sa.text(
            "INSERT INTO cos_user_pin (user_id, kind, target_id) VALUES (:u, :k, :t) ON CONFLICT DO NOTHING"
        ), {"u": actor.id, "k": kind, "t": target_id})
    else:
        await db.execute(sa.text("DELETE FROM cos_user_pin WHERE user_id = :u AND kind = :k AND target_id = :t"),
                         {"u": actor.id, "k": kind, "t": target_id})
    await events.record(db, actor, "pin.changed", "user", actor.id, users=[actor.id],
                        data={"kind": kind, "target_id": target_id, "on": on})
    await db.commit()
    return {"kind": kind, "target_id": target_id, "pinned": on}


# --------------------------------------------------------------------------- priorities and privacy

async def set_priority(db: AsyncSession, actor: Actor, code: str, priority, note: str | None = None,
                       version: int | None = None) -> dict:
    """Set or clear P1-P3. From a director it is Sir's priority: locked, and it flows down to every
    open subtask (they show "from PROD-12"). Clearing it takes the inherited copies away too."""
    task = await _locked(db, actor, code, edit=False)
    if not policy.can_set_priority(actor, task):
        raise Forbidden("Priorities are set by Sir, or by the department head when Sir hasn't set one.")
    await _check_version(db, task, version)
    level = _priority(priority)
    note = (note or "").strip()[:300] or None
    by_sir = actor.is_director and level is not None
    now = clock.now()
    values = {
        "priority_level": level, "priority_note": note if level else None, "priority_from": None, "priority_ack_at": None,
        "ceo_priority": f"P{level}" if by_sir else None,
        "ceo_priority_set_at": _naive_utc(now) if by_sir else None,
        "ceo_priority_set_by_id": actor.id if by_sir else None,
    }
    await _begin(db)
    await _update(db, task["id"], values)
    old = f"P{task['priority_level']}" if task["priority_level"] else None
    new = f"P{level}" if level else None
    await _event(db, actor, "task.priority", task, {"from": old, "to": new, "by_sir": by_sir, "note": note})

    # flow down: open subtasks (any depth) that have no stronger priority of their own
    if level is not None:
        rows = (await db.execute(sa.text("""
            WITH RECURSIVE sub AS (
                SELECT id FROM task WHERE parent_id = :root AND NOT COALESCE(is_deleted, false)
                UNION ALL
                SELECT t.id FROM task t JOIN sub ON t.parent_id = sub.id WHERE NOT COALESCE(t.is_deleted, false)
            )
            UPDATE task t SET priority_level = :lvl, priority_from = :root, priority_note = NULL, priority_ack_at = NULL,
                   ceo_priority = :cp, ceo_priority_set_at = :cp_at, ceo_priority_set_by_id = :cp_by,
                   updated_at = :now, version = t.version + 1
            FROM sub WHERE t.id = sub.id AND t.state <> 'completed'
              AND (t.priority_from = :root OR t.priority_level IS NULL OR t.priority_level > :lvl)
            RETURNING t.id, t.owner_id, t.assigned_by_id, t.dept_id, t.is_private
        """), {"root": task["id"], "lvl": level, "cp": values["ceo_priority"], "cp_at": values["ceo_priority_set_at"],
               "cp_by": values["ceo_priority_set_by_id"], "now": _naive_utc(now)})).mappings().all()
    else:
        rows = (await db.execute(sa.text("""
            UPDATE task t SET priority_level = NULL, priority_from = NULL, priority_ack_at = NULL,
                   ceo_priority = NULL, ceo_priority_set_at = NULL, ceo_priority_set_by_id = NULL,
                   updated_at = :now, version = t.version + 1
            WHERE t.priority_from = :root AND NOT COALESCE(t.is_deleted, false)
            RETURNING t.id, t.owner_id, t.assigned_by_id, t.dept_id, t.is_private
        """), {"root": task["id"], "now": _naive_utc(now)})).mappings().all()
    for r in rows:
        await _event(db, actor, "task.priority", dict(r),
                     {"to": new, "by_sir": by_sir, "inherited_from": task["code"]})
    return await _finish(db, task["id"])


async def acknowledge_priority(db: AsyncSession, actor: Actor, code: str) -> dict:
    """The owner says "got it", so Sir can see the priority landed."""
    task = await _locked(db, actor, code, edit=False)
    if not policy.can_acknowledge_priority(actor, task):
        raise Forbidden("Only the task's owner can acknowledge its priority.")
    if not task["priority_level"]:
        raise Invalid("This task has no priority to acknowledge.")
    await _begin(db)
    await _update(db, task["id"], {"priority_ack_at": clock.now()})
    await _event(db, actor, "task.priority_ack", task, {"priority": f"P{task['priority_level']}"})
    return await _finish(db, task["id"])


async def set_private(db: AsyncSession, actor: Actor, code: str, private: bool, version: int | None = None) -> dict:
    task = await _locked(db, actor, code, edit=False)
    if not policy.can_make_private(actor, task):
        raise Forbidden("Only the owner, whoever created it, or the Director can change who sees this task.")
    await _check_version(db, task, version)
    if bool(task["is_private"]) == bool(private):
        return await get(db, actor, code)
    await _begin(db)
    await _update(db, task["id"], {"is_private": bool(private)})
    await _event(db, actor, "task.private" if private else "task.shared", task, {})
    return await _finish(db, task["id"])


# --------------------------------------------------------------------------- planning the day

async def schedule(db: AsyncSession, actor: Actor, codes: list[str], day: date | None, start=None, end=None,
                   reason: str | None = None) -> list[dict]:
    """Put one or more tasks in a slot (dropped or stretched on the day timeline), all in one go.
    Tasks given the same slot are one block. No start: take them off the clock but keep the day.
    Pushing a task that was due today or earlier to a later day still needs a reason."""
    codes = [c for c in dict.fromkeys(str(c).strip() for c in codes or []) if c]
    if not codes:
        raise Invalid("Pick at least one task.", field="codes")
    if len(codes) > 50:
        raise Invalid("At most 50 tasks at a time.", field="codes")
    tasks = [await _locked(db, actor, c) for c in codes]
    first_est = next((t["estimate_minutes"] for t in tasks if t["estimate_minutes"]), None)
    slot = _slot(start, end, first_est)
    today = clock.today()
    why = None
    for t in tasks:
        if t["state"] == "completed" and slot["pstart"] is not None and t["plan_date"] != day:
            raise Invalid(f"{t['path_code'] or t['title']} is already completed.")
        if day and t["plan_date"] and t["plan_date"] <= today and day > t["plan_date"] and t["state"] != "completed":
            why = why or _reason(reason, "moving it to a later day")
    await _begin(db)
    now = _naive_utc(clock.now())
    for t in tasks:
        moved = why is not None and day and t["plan_date"] and day > t["plan_date"]
        await db.execute(sa.text(
            "UPDATE task SET plan_date = :day, plan_start = :pstart, plan_end = :pend, updated_at = :now, version = version + 1"
            + (", moved_from = plan_date, moved_reason = :why, move_count = move_count + 1" if moved else "")
            + " WHERE id = :i"
        ), {"day": day, **slot, "now": now, "why": why, "i": t["id"]})
        await _event(db, actor, "task.planned", t, {
            "date": day.isoformat() if day else None,
            "start": slot["pstart"].strftime("%H:%M") if slot["pstart"] else None,
            "end": slot["pend"].strftime("%H:%M") if slot["pend"] else None,
            "with": len(tasks) - 1, **({"reason": why} if moved else {}),
        })
    rows = await snapshot.by_ids(db, [t["id"] for t in tasks])
    await db.commit()
    return [snapshot.public(rows[t["id"]]) for t in tasks]


async def set_objective(db: AsyncSession, actor: Actor, code: str, objective_id: int | None,
                        version: int | None = None) -> dict:
    """Move a task under an objective (it gets that objective's next code) or out of it."""
    task = await _locked(db, actor, code)
    await _check_version(db, task, version)
    if objective_id is not None:
        ok = (await db.execute(sa.text(
            "SELECT 1 FROM cos_objective WHERE id = :o AND NOT COALESCE(is_deleted, false)"), {"o": objective_id})).first()
        if not ok:
            raise Invalid("That objective doesn't exist any more.", field="objective_id")
    if objective_id == task["objective_id"] and task["parent_id"] is None:
        return await get(db, actor, code)
    await _begin(db)
    await _link(db, actor, task["id"], objective_id)
    await _update(db, task["id"], {})
    await _event(db, actor, "task.linked", task, {"objective_id": objective_id})
    return await _finish(db, task["id"])


async def set_objective_priority(db: AsyncSession, actor: Actor, objective_id: int, priority,
                                 note: str | None = None) -> dict:
    """Sir marks an objective P1-P3 (or clears it). Every task under it, and their subtasks, take it
    unless the task has its own mark. Same column main's Departments page uses."""
    if not actor.is_director:
        raise Forbidden("Only Sir sets the priority of an objective.")
    level = _priority(priority)
    obj = (await db.execute(sa.text(
        "SELECT id, priority FROM cos_objective WHERE id = :o AND NOT COALESCE(is_deleted, false) FOR UPDATE"
    ), {"o": objective_id})).mappings().first()
    if not obj:
        raise NotFound("No such objective.")
    new = f"P{level}" if level else None
    await _begin(db)
    if new != obj["priority"]:
        await db.execute(sa.text(
            "UPDATE cos_objective SET priority = :p, priority_set_at = :at, priority_set_by_id = :by, updated_at = :at "
            "WHERE id = :o"
        ), {"p": new, "at": _naive_utc(clock.now()) if new else None, "by": actor.id if new else None, "o": objective_id})
    # the trigger already moved the tasks; tell every screen about each one
    rows = (await db.execute(sa.text("""
        SELECT t.id, t.owner_id, t.assigned_by_id, t.dept_id, t.is_private FROM task t
        WHERE t.objective_id IN (SELECT id FROM cos_objective WHERE id = :o OR parent_id = :o)
          AND NOT COALESCE(t.is_deleted, false)
    """), {"o": objective_id})).mappings().all()
    for r in rows:
        await _event(db, actor, "task.priority", dict(r), {"to": new, "by_sir": True, "objective_id": objective_id,
                                                           "note": (note or "").strip()[:300] or None})
    await db.commit()
    return {"objective_id": objective_id, "priority": new, "tasks": len(rows)}
