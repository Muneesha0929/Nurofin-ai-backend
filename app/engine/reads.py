"""Screen reads: ONE call per screen, a fixed small number of queries per call (never one per row).

  my_day      My day board: Today / Tomorrow / Upcoming / Someday, what I'm running, forgotten timers
  team_today  Sir's overview: who is on what right now, hours, done, came up, moved, stuck, late
  calendar    sessions + planned tasks for a day / week / month
  sheet       the Excel tracker, paged
  task_detail the task panel: task, checklist, time, comments, history
  search      ⌘K
  priorities  Sir's P1-P3 board: what matters most, who has it, did it land (acknowledged)
  activity    the pulse: who did what, newest first, in plain words
"""
from __future__ import annotations

import base64
import json
from datetime import date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import clock, messages, policy, snapshot, timecalc
from app.engine.errors import Forbidden, Invalid, NotFound
from app.engine.policy import Actor

MAX_ROWS = 200


def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


# --------------------------------------------------------------------------- people

async def people(db: AsyncSession, actor: Actor, dept_id: int | None = None) -> list[dict]:
    """People this actor can see, with their departments. One query."""
    rows = (await db.execute(sa.text("""
        SELECT u.id, COALESCE(u.full_name, u.email) AS name, COALESCE(u.role, 'employee') AS role,
               u.profile_picture AS avatar,
               COALESCE(array_agg(DISTINCT d.id) FILTER (WHERE d.id IS NOT NULL), '{}') AS dept_ids,
               COALESCE(array_agg(DISTINCT d.id) FILTER (WHERE d.hod_id = u.id), '{}') AS leads
        FROM "user" u
        LEFT JOIN cos_department d ON NOT COALESCE(d.is_deleted, false) AND (d.hod_id = u.id OR EXISTS (
            SELECT 1 FROM cos_department_member m WHERE m.department_id = d.id AND m.user_id = u.id))
        WHERE COALESCE(u.is_active, true) AND NOT COALESCE(u.is_deleted, false)
        GROUP BY u.id ORDER BY lower(COALESCE(u.full_name, u.email))
    """))).mappings().all()
    out = []
    for r in rows:
        depts = frozenset(r["dept_ids"])
        if not policy.can_see_person(actor, r["id"], depts):
            continue
        if dept_id is not None and dept_id not in depts:
            continue
        out.append({"id": r["id"], "name": r["name"], "role": r["role"], "avatar": r["avatar"],
                    "dept_ids": sorted(depts), "leads": sorted(r["leads"]),
                    "can_assign": policy.can_assign_to(actor, r["id"])})
    return out


async def departments(db: AsyncSession, actor: Actor) -> list[dict]:
    rows = (await db.execute(sa.text(
        "SELECT id, name, short_code, hod_id FROM cos_department WHERE NOT COALESCE(is_deleted, false) ORDER BY name"
    ))).mappings().all()
    return [{"id": r["id"], "name": r["name"], "code": r["short_code"], "hod_id": r["hod_id"],
             "mine": r["id"] in actor.member_of}
            for r in rows if policy.can_see_department(actor, r["id"])]


# --------------------------------------------------------------------------- sessions helper

async def _sessions(db: AsyncSession, user_ids: list[int], lo: datetime, hi: datetime) -> list[dict]:
    if not user_ids:
        return []
    rows = (await db.execute(sa.text("""
        SELECT s.id, s.user_id, s.task_id, s.started_at, s.ended_at, s.source, t.code, t.path_code, t.title, t.came_up
        FROM cos_work_session s JOIN task t ON t.id = s.task_id
        WHERE NOT s.is_deleted AND NOT COALESCE(t.is_deleted, false)
          AND s.user_id = ANY(:users) AND s.started_at < :hi AND COALESCE(s.ended_at, :now) > :lo
        ORDER BY s.started_at
    """), {"users": user_ids, "lo": lo, "hi": hi, "now": clock.now()})).mappings().all()
    return [dict(r) for r in rows]


def _session_json(s: dict) -> dict:
    return {"id": s["id"], "user_id": s["user_id"], "task_code": s["code"], "task_path_code": s["path_code"], "task_title": s["title"],
            "started_at": _iso(s["started_at"]), "ended_at": _iso(s["ended_at"]), "source": s["source"],
            "came_up": s["came_up"]}


# --------------------------------------------------------------------------- My day

async def my_day(db: AsyncSession, actor: Actor, day: date | None = None) -> dict:
    today = day or clock.today()
    tomorrow = today + timedelta(days=1)
    lo, hi = clock.day_bounds(today)
    rows = await snapshot.load(db, """
        t.owner_id = :me AND (
            t.state <> 'completed'
            OR (t.completed_at >= :lo AND t.completed_at < :hi)
            OR EXISTS (SELECT 1 FROM cos_work_session s WHERE s.task_id = t.id AND s.user_id = :me
                       AND NOT s.is_deleted AND s.ended_at IS NULL))
    """, {"me": actor.id, "lo": lo, "hi": hi},
        order="COALESCE(t.sort_key, 1e12), t.priority_level NULLS LAST, t.id", limit=500)

    cols = {"today": [], "tomorrow": [], "upcoming": [], "someday": []}
    for r in rows:
        p = r["plan_date"]
        if r["state"] == "completed" or r["running_user_ids"]:
            col = "today"
        elif p is None:
            col = "someday"
        elif p <= today:
            col = "today"
        elif p == tomorrow:
            col = "tomorrow"
        else:
            col = "upcoming"
        cols[col].append(snapshot.public(r))

    # what I'm running anywhere (including tasks I don't own), and timers left on from earlier days
    sessions = await _sessions(db, [actor.id], lo - timedelta(days=7), hi)
    running = [_session_json(s) for s in sessions if s["ended_at"] is None]
    forgotten = [s for s in running if datetime.fromisoformat(s["started_at"]) < lo]
    worked = timecalc.worked_minutes_on(today, [(s["started_at"], s["ended_at"]) for s in sessions])
    unread = await messages.load(db, actor, unread_only=True, limit=20)
    return {
        "date": today.isoformat(),
        "columns": cols,
        "running": running,
        "forgotten_timers": forgotten,
        "totals": {
            "worked_minutes": worked,
            "done_today": sum(1 for t in cols["today"] if t["state"] == "completed"),
            "open_today": sum(1 for t in cols["today"] if t["state"] != "completed"),
        },
        "messages": {"unread": unread, "unread_count": len(unread)},
    }


# --------------------------------------------------------------------------- Team today (sir's overview)

async def team_today(db: AsyncSession, actor: Actor, dept_id: int | None = None, day: date | None = None) -> dict:
    today = day or clock.today()
    lo, hi = clock.day_bounds(today)
    if not policy.can_see_department(actor, dept_id):
        raise Forbidden("You can only see your own department.")
    team = await people(db, actor, dept_id)
    ids = [p["id"] for p in team]
    scope, sp = policy.scope_sql(actor)
    dept_filter = " AND t.dept_id = :dept" if dept_id is not None else ""

    sessions = await _sessions(db, ids, lo, hi)
    tasks_today = await snapshot.load(db, f"""
        {scope}{dept_filter} AND t.owner_id = ANY(:ids) AND (
            (t.state <> 'completed' AND t.plan_date <= :today)
            OR (t.completed_at >= :lo AND t.completed_at < :hi)
            OR t.blocked)
    """, {**sp, "ids": ids, "today": today, "lo": lo, "hi": hi, "dept": dept_id}, limit=2000)
    late = await snapshot.load(db, f"""
        {scope}{dept_filter} AND t.state <> 'completed' AND t.due_date < :today
    """, {**sp, "today": today, "dept": dept_id}, order="t.due_date, t.id", limit=MAX_ROWS)
    moved = (await db.execute(sa.text(f"""
        SELECT e.entity_id AS task_id, e.actor_id, e.data, t.owner_id, t.code, t.title
        FROM cos_event e JOIN task t ON t.id = e.entity_id
        WHERE e.entity_type = 'task' AND e.type = 'task.moved' AND e.at >= :lo AND e.at < :hi
          AND {scope}{dept_filter} AND t.owner_id = ANY(:ids)
        ORDER BY e.id
    """), {**sp, "ids": ids, "lo": lo, "hi": hi, "dept": dept_id})).mappings().all()

    last_seen = dict((await db.execute(sa.text(
        "SELECT actor_id, max(at) FROM cos_event WHERE actor_id = ANY(:ids) AND at >= :lo GROUP BY actor_id"
    ), {"ids": ids, "lo": lo})).all())
    prio = await snapshot.load(db, f"""
        {scope} AND t.owner_id = ANY(:ids) AND t.priority_level IS NOT NULL AND t.state <> 'completed'
    """, {**sp, "ids": ids}, order="t.priority_level, t.due_date NULLS LAST, t.id", limit=MAX_ROWS)

    by_person = {p["id"]: {**p, "running": [], "strip": [], "worked_minutes": 0, "done": [], "planned": [],
                           "came_up": [], "moved": [], "blocked": [], "priorities": [],
                           "last_active_at": _iso(last_seen.get(p["id"]))} for p in team}
    for r in prio:
        if r["owner_id"] in by_person:
            by_person[r["owner_id"]]["priorities"].append(snapshot.public(r))
    for s in sessions:
        by_person[s["user_id"]]["strip"].append(_session_json(s))
        if s["ended_at"] is None:
            by_person[s["user_id"]]["running"].append(_session_json(s))
    for pid, p in by_person.items():
        mine = [(s["started_at"], s["ended_at"]) for s in sessions if s["user_id"] == pid]
        p["worked_minutes"] = timecalc.worked_minutes_on(today, mine)
    for r in tasks_today:
        p = by_person.get(r["owner_id"])
        if not p:
            continue
        t = snapshot.public(r)
        if r["state"] == "completed":
            p["done"].append(t)
        elif r["plan_date"] is not None and r["plan_date"] <= today:
            p["planned"].append(t)
        if r["came_up"] and r["created_at"] and lo.replace(tzinfo=None) <= r["created_at"] < hi.replace(tzinfo=None):
            p["came_up"].append(t)
        if r["blocked"]:
            p["blocked"].append(t)
    for m in moved:
        p = by_person.get(m["owner_id"])
        if p:
            p["moved"].append({"code": m["code"], "title": m["title"], "reason": (m["data"] or {}).get("reason"),
                               "to": (m["data"] or {}).get("to")})

    for p in by_person.values():
        p["status"] = ("working" if p["running"] else "blocked" if p["blocked"] and not p["strip"]
                       else "paused" if p["strip"] else "not_started")
    persons = list(by_person.values())
    depts = await departments(db, actor)
    members = (await db.execute(sa.text(
        "SELECT department_id, array_agg(user_id ORDER BY user_id) FROM cos_department_member GROUP BY department_id"
    ))).all()
    member_map = {d: list(u) for d, u in members}
    in_dept = {u for us in member_map.values() for u in us} | {d["hod_id"] for d in depts if d["hod_id"]}
    return {
        "org": {
            "directors": [p["id"] for p in persons if p["role"] in policy.DIRECTOR_ROLES],
            "departments": [{**d, "member_ids": [u for u in member_map.get(d["id"], []) if u in by_person]}
                            for d in depts],
            "no_department": [p["id"] for p in persons
                              if p["id"] not in in_dept and p["role"] not in policy.DIRECTOR_ROLES],
        },
        "date": today.isoformat(),
        "dept_id": dept_id,
        "headline": {
            "on_something_now": sum(1 for p in persons if p["running"]),
            "people": len(persons),
            "worked_minutes": sum(p["worked_minutes"] for p in persons),
            "done_today": sum(len(p["done"]) for p in persons),
            "came_up_today": sum(len(p["came_up"]) for p in persons),
            "moved_today": sum(len(p["moved"]) for p in persons),
            "blocked": sum(len(p["blocked"]) for p in persons),
            "late": len(late),
        },
        "people": persons,
        "late": [snapshot.public(r) for r in late],
    }


# --------------------------------------------------------------------------- Calendar

async def calendar(db: AsyncSession, actor: Actor, view: str, day: date, person_id: int | None = None,
                   dept_id: int | None = None) -> dict:
    if view == "day":
        first, last = day, day
    elif view == "week":
        first = day - timedelta(days=day.weekday())
        last = first + timedelta(days=6)
    elif view == "month":
        first = day.replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    else:
        raise Invalid("view must be day, week or month.", field="view")
    team = await people(db, actor, dept_id)
    if person_id is not None:
        team = [p for p in team if p["id"] == person_id]
        if not team:
            raise Forbidden("You can't see that person's calendar.")
    ids = [p["id"] for p in team]
    lo, _ = clock.day_bounds(first)
    _, hi = clock.day_bounds(last)
    sessions = await _sessions(db, ids, lo, hi)
    scope, sp = policy.scope_sql(actor)
    planned = await snapshot.load(db, f"""
        {scope} AND t.owner_id = ANY(:ids) AND t.plan_date BETWEEN :first AND :last
    """, {**sp, "ids": ids, "first": first, "last": last}, order="t.plan_date, t.id", limit=2000)
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    totals = {}
    for pid in ids:
        mine = [(s["started_at"], s["ended_at"]) for s in sessions if s["user_id"] == pid]
        totals[pid] = {d.isoformat(): m for d, m in timecalc.worked_by_day(mine, days).items()}
    return {
        "view": view, "from": first.isoformat(), "to": last.isoformat(),
        "people": team,
        "sessions": [_session_json(s) for s in sessions],
        "planned": [snapshot.public(r) for r in planned],
        "worked_minutes": totals,
    }


# --------------------------------------------------------------------------- Sheet (the Excel tracker)

def _cursor_out(row) -> str:
    return base64.urlsafe_b64encode(json.dumps({"id": row["id"]}).encode()).decode()


def _cursor_in(c: str | None) -> int | None:
    if not c:
        return None
    try:
        return int(json.loads(base64.urlsafe_b64decode(c.encode()))["id"])
    except Exception:
        raise Invalid("Bad cursor.", field="cursor")


async def sheet(db: AsyncSession, actor: Actor, *, state: str | None = None, owner_id: int | None = None,
                dept_id: int | None = None, q: str | None = None, late_only: bool = False,
                came_up: bool | None = None, cursor: str | None = None, limit: int = 100) -> dict:
    limit = max(1, min(int(limit), MAX_ROWS))
    scope, params = policy.scope_sql(actor)
    conds = [scope]
    if state:
        if state not in ("not_started", "in_progress", "paused", "completed"):
            raise Invalid("Unknown status.", field="state")
        conds.append("t.state = :state")
        params["state"] = state
    if owner_id:
        conds.append("t.owner_id = :owner")
        params["owner"] = owner_id
    if dept_id:
        conds.append("t.dept_id = :dept")
        params["dept"] = dept_id
    if late_only:
        conds.append("t.state <> 'completed' AND t.due_date < :today")
        params["today"] = clock.today()
    if came_up is not None:
        conds.append("t.came_up = :came_up")
        params["came_up"] = came_up
    if q:
        conds.append("(t.title ILIKE :q OR t.code ILIKE :q)")
        params["q"] = f"%{q.strip()}%"
    after = _cursor_in(cursor)
    if after:
        conds.append("t.id < :after")
        params["after"] = after
    rows = await snapshot.load(db, " AND ".join(conds), params, order="t.id DESC", limit=limit + 1)
    more = len(rows) > limit
    rows = rows[:limit]
    return {"rows": [snapshot.public(r) for r in rows], "next_cursor": _cursor_out(rows[-1]) if more else None}


# --------------------------------------------------------------------------- Task panel

async def task_detail(db: AsyncSession, actor: Actor, code: str) -> dict:
    raw = await snapshot.by_code(db, code)
    if not raw or raw["is_deleted"] or not policy.can_view(actor, raw):
        raise NotFound(f"No task {code}.")
    tid = raw["id"]
    row = (await snapshot.by_ids(db, [tid]))[tid]
    checklist = (await db.execute(sa.text("""
        SELECT id, title, is_completed AS done, sort_order FROM taskchecklist
        WHERE task_id = :t AND NOT COALESCE(is_deleted, false) ORDER BY sort_order, id
    """), {"t": tid})).mappings().all()
    sessions = (await db.execute(sa.text("""
        SELECT s.id, s.user_id, u.full_name AS user_name, s.started_at, s.ended_at, s.source, s.note
        FROM cos_work_session s JOIN "user" u ON u.id = s.user_id
        WHERE s.task_id = :t AND NOT s.is_deleted ORDER BY s.started_at DESC LIMIT 200
    """), {"t": tid})).mappings().all()
    comments = (await db.execute(sa.text("""
        SELECT c.id, c.user_id, u.full_name AS user_name, c.content AS text, c.created_at
        FROM taskcomment c JOIN "user" u ON u.id = c.user_id
        WHERE c.task_id = :t AND NOT COALESCE(c.is_deleted, false) ORDER BY c.id DESC LIMIT 100
    """), {"t": tid})).mappings().all()
    history = (await db.execute(sa.text("""
        SELECT e.id, e.type, e.at, e.actor_id, u.full_name AS actor_name, e.source, e.data
        FROM cos_event e LEFT JOIN "user" u ON u.id = e.actor_id
        WHERE e.entity_type = 'task' AND e.entity_id = :t ORDER BY e.id DESC LIMIT 100
    """), {"t": tid})).mappings().all()
    legacy = (await db.execute(sa.text("""
        SELECT h.action, h.description, h.old_value, h.new_value, h.created_at, u.full_name AS actor_name
        FROM taskhistory h LEFT JOIN "user" u ON u.id = h.performed_by_id
        WHERE h.task_id = :t ORDER BY h.id DESC LIMIT 50
    """), {"t": tid})).mappings().all()
    links = (await db.execute(sa.text("""
        SELECT id, from_type, from_id, to_type, to_id, kind FROM cos_link
        WHERE (from_type = 'task' AND from_id = :t) OR (to_type = 'task' AND to_id = :t) ORDER BY id
    """), {"t": tid})).mappings().all()
    subtasks = await snapshot.load(db, "t.parent_id = :t", {"t": tid}, limit=MAX_ROWS)
    task = snapshot.public(row)
    task["can_edit"] = policy.can_edit(actor, raw)
    task["can"] = {"edit": task["can_edit"], "delete": policy.can_delete(actor, raw),
                   "set_priority": policy.can_set_priority(actor, raw),
                   "acknowledge": policy.can_acknowledge_priority(actor, raw) and bool(raw["priority_level"]),
                   "make_private": policy.can_make_private(actor, raw)}
    return {
        "task": task,
        "checklist": [dict(c) for c in checklist],
        "subtasks": [snapshot.public(s) for s in subtasks if policy.can_view(actor, s)],
        "sessions": [{**{k: _iso(v) for k, v in s.items()},
                      "can_edit": policy.can_edit_session(actor, s["user_id"], raw)} for s in sessions],
        "comments": [{k: _iso(v) for k, v in c.items()} for c in comments],
        "history": [{k: _iso(v) for k, v in h.items()} for h in history],
        "history_before_2_0": [{k: _iso(v) for k, v in h.items()} for h in legacy],
        "links": [dict(link) for link in links],
    }


# --------------------------------------------------------------------------- ⌘K search

async def search(db: AsyncSession, actor: Actor, q: str) -> dict:
    q = (q or "").strip()
    if not q:
        return {"tasks": [], "people": []}
    scope, sp = policy.scope_sql(actor)
    tasks = await snapshot.load(db, f"""
        {scope} AND (upper(t.code) = upper(:q) OR upper(t.path_code) = upper(:q) OR t.path_code ILIKE :under
                     OR t.title ILIKE :like)
    """, {**sp, "q": q, "under": f"{q}.%", "like": f"%{q}%"},
        order="(upper(t.code) = upper(:q) OR upper(t.path_code) = upper(:q)) DESC, (t.state = 'completed'), t.path_code NULLS LAST, t.id DESC",
        limit=30)
    found_people = [p for p in await people(db, actor) if q.lower() in (p["name"] or "").lower()][:10]
    return {"tasks": [snapshot.public(t) for t in tasks], "people": found_people}


# --------------------------------------------------------------------------- Sir's priorities

async def priorities(db: AsyncSession, actor: Actor, mine: bool = False) -> dict:
    """Every open P1-P3 the actor can see (or just their own), plus what was finished this week."""
    scope, sp = policy.scope_sql(actor)
    who = " AND t.owner_id = :me" if mine else ""
    week_ago = clock.now() - timedelta(days=7)
    rows = await snapshot.load(db, f"""
        {scope}{who} AND t.priority_level IS NOT NULL
        AND (t.state <> 'completed' OR t.completed_at >= :week)
    """, {**sp, "me": actor.id, "week": week_ago},
        order="t.priority_level, (t.state = 'completed'), t.due_date NULLS LAST, t.ceo_priority_set_at DESC NULLS LAST, t.id",
        limit=MAX_ROWS)
    out = {"P1": [], "P2": [], "P3": [], "done_this_week": []}
    for r in rows:
        # the team view lists what Sir marked, not every copy that flowed down from it
        if not mine and (r["priority_from"] or r["priority_from_objective"]):
            continue
        t = snapshot.public(r)
        (out["done_this_week"] if r["state"] == "completed" else out[t["priority"]]).append(t)
    open_ = out["P1"] + out["P2"] + out["P3"]
    objectives = await _priority_objectives(db, actor, mine)
    return {
        **out,
        "objectives": objectives,
        "counts": {k: len(out[k]) for k in ("P1", "P2", "P3")},
        "not_acknowledged": sum(1 for t in open_ if t["priority_info"] and not t["priority_info"]["acknowledged_at"]
                                and not t["priority_info"]["inherited_from"]),
        "late": sum(1 for t in open_ if t["late_days"]),
        "can_set": actor.is_director or actor.is_hod,
    }


async def _priority_objectives(db: AsyncSession, actor: Actor, mine: bool) -> dict:
    """Objectives Sir marked P1-P3, with how their tasks are going (one query)."""
    rows = (await db.execute(sa.text("""
        SELECT o.id, o.title, o.priority, cos_objective_code(o.id) AS code, o.department_id, d.name AS dept_name,
               count(t.id) FILTER (WHERE t.state <> 'completed') AS open,
               count(t.id) FILTER (WHERE t.state = 'completed') AS done,
               count(t.id) FILTER (WHERE t.state <> 'completed' AND t.owner_id = :me) AS mine,
               bool_or(EXISTS (SELECT 1 FROM cos_work_session s WHERE s.task_id = t.id AND s.ended_at IS NULL
                                AND NOT s.is_deleted)) AS working,
               array_remove(array_agg(DISTINCT u.full_name) FILTER (WHERE t.state <> 'completed'), NULL) AS owners
        FROM cos_objective o
        JOIN cos_department d ON d.id = o.department_id
        LEFT JOIN task t ON t.priority_from_objective = o.id AND NOT COALESCE(t.is_deleted, false)
                        AND NOT COALESCE(t.is_private, false)
        LEFT JOIN "user" u ON u.id = t.owner_id
        WHERE o.priority IN ('P1','P2','P3') AND NOT COALESCE(o.is_deleted, false) AND o.status <> 'done'
        GROUP BY o.id, d.name
        ORDER BY o.priority, o.department_id, o.id
    """), {"me": actor.id})).mappings().all()
    out = {"P1": [], "P2": [], "P3": []}
    for r in rows:
        if mine and not r["mine"]:
            continue
        out[r["priority"]].append({
            "id": r["id"], "code": r["code"], "title": r["title"], "priority": r["priority"],
            "dept": {"id": r["department_id"], "name": r["dept_name"]},
            "open": r["open"], "done": r["done"], "mine": r["mine"], "working": bool(r["working"]),
            "owners": list(r["owners"] or []),
        })
    return out


# --------------------------------------------------------------------------- where a task goes

def _quarter(today: date) -> tuple[int, int]:
    """Main's quarters: April starts Q1 of that fiscal year."""
    return (today.year, (today.month - 4) // 3 + 1) if today.month >= 4 else (today.year - 1, 4)


async def tree(db: AsyncSession, actor: Actor) -> dict:
    """Every department and this quarter's objectives (with sub-objectives), for the quick-add picker."""
    fy, q = _quarter(clock.today())
    depts = (await db.execute(sa.text("""
        SELECT d.id, d.name, cos_code_prefix(d.id) AS code, d.hod_id, u.full_name AS hod_name
        FROM cos_department d LEFT JOIN "user" u ON u.id = d.hod_id
        WHERE NOT COALESCE(d.is_deleted, false) ORDER BY d.name
    """))).mappings().all()
    objs = (await db.execute(sa.text("""
        SELECT o.id, o.department_id, o.parent_id, o.title, o.priority, o.status, o.deadline,
               cos_objective_code(o.id) AS code, o.owner_id, u.full_name AS owner_name,
               count(t.id) FILTER (WHERE t.state <> 'completed') AS open, count(t.id) FILTER (WHERE t.state = 'completed') AS done
        FROM cos_objective o
        LEFT JOIN "user" u ON u.id = o.owner_id
        LEFT JOIN task t ON t.objective_id = o.id AND NOT COALESCE(t.is_deleted, false)
        WHERE o.fiscal_year = :fy AND o.quarter_number = :q AND NOT COALESCE(o.is_deleted, false)
        GROUP BY o.id, u.full_name
        ORDER BY o.department_id, o.parent_id NULLS FIRST, o.seq
    """), {"fy": fy, "q": q})).mappings().all()
    seen = [d for d in depts if policy.can_see_department(actor, d["id"])]
    ids = {d["id"] for d in seen}
    # parents first, each followed by its own sub-objectives (PROD-1, PROD-1.1, PROD-2)
    kids = {}
    for o in objs:
        kids.setdefault(o["parent_id"], []).append(o)
    ordered, live = [], {o["id"] for o in objs}

    def walk(o):
        ordered.append(o)
        for k in kids.get(o["id"], []):
            walk(k)
    for o in objs:
        if o["parent_id"] is None or o["parent_id"] not in live:
            walk(o)
    objs = ordered
    return {
        "quarter": {"fiscal_year": fy, "quarter": q},
        "departments": [{"id": d["id"], "name": d["name"], "code": d["code"],
                         "hod": {"id": d["hod_id"], "name": d["hod_name"]} if d["hod_id"] else None,
                         "mine": d["id"] in actor.member_of} for d in seen],
        "objectives": [{"id": o["id"], "dept_id": o["department_id"], "parent_id": o["parent_id"], "code": o["code"],
                        "title": o["title"], "priority": o["priority"], "status": o["status"], "deadline": o["deadline"],
                        "owner": {"id": o["owner_id"], "name": o["owner_name"]} if o["owner_id"] else None,
                        "open": o["open"], "done": o["done"]} for o in objs if o["department_id"] in ids],
        "can_set_priority": actor.is_director,
    }


# --------------------------------------------------------------------------- Activity (the pulse)

ACTIVITY_WORDS = {
    "task.created": "added", "task.updated": "updated", "task.started": "started", "task.paused": "paused",
    "task.completed": "finished", "task.reopened": "reopened", "task.moved": "moved", "task.handed_over": "handed over",
    "task.blocked": "is stuck on", "task.unblocked": "got unstuck on", "task.deleted": "removed",
    "task.priority": "set the priority of", "task.priority_ack": "acknowledged", "task.state": "changed the status of",
    "task.commented": "commented on", "task.private": "made private", "task.shared": "shared",
    "task.planned": "planned", "task.linked": "filed",
    "session.added": "logged time on", "session.edited": "corrected time on", "session.deleted": "removed time from", "session.removed": "removed time from",
    "message.withdrawn": "withdrew a message",
    "message.posted": "posted a message", "runway.changed": "updated the Runway",
}


async def activity(db: AsyncSession, actor: Actor, before_id: int | None = None, limit: int = 40) -> dict:
    """Newest first, only what this actor may see. Reads in batches so filtering never shortens a page
    silently; at most a few batches per call."""
    limit = max(1, min(int(limit), 100))
    out: list[dict] = []
    cursor = before_id
    for _ in range(5):
        rows = (await db.execute(sa.text(f"""
            SELECT e.id, e.at, e.type, e.entity_type, e.entity_id, e.actor_id, au.full_name AS actor_name,
                   e.scope_all, e.scope_depts, e.scope_users, e.source, e.data,
                   t.code, t.path_code, t.title, t.owner_id, t.assigned_by_id, t.dept_id, t.is_private,
                   COALESCE(t.is_deleted, false) AS is_deleted, ow.full_name AS owner_name
            FROM cos_event e
            LEFT JOIN "user" au ON au.id = e.actor_id
            LEFT JOIN task t ON e.entity_type = 'task' AND t.id = e.entity_id
            LEFT JOIN "user" ow ON ow.id = t.owner_id
            WHERE {"e.id < :before" if cursor else "true"} AND e.type NOT IN ('message.read', 'pin.changed', 'task.planned')  -- planning is in each task's history, not the feed
            ORDER BY e.id DESC LIMIT 200
        """), {"before": cursor})).mappings().all()
        if not rows:
            break
        for r in rows:
            cursor = r["id"]
            ev = {"scope_all": r["scope_all"], "scope_depts": r["scope_depts"], "scope_users": r["scope_users"],
                  "actor_id": r["actor_id"], "type": r["type"]}
            if r["entity_type"] == "task":
                if r["code"] is None or not policy.can_view(actor, dict(r)):
                    continue
            elif not policy.can_see_event(actor, ev):
                continue
            out.append({
                "id": r["id"], "at": _iso(r["at"]), "type": r["type"], "source": r["source"],
                "actor": {"id": r["actor_id"], "name": r["actor_name"]} if r["actor_id"] else None,
                "verb": ACTIVITY_WORDS.get(r["type"], r["type"].split(".")[-1].replace("_", " ")),
                "task": {"code": r["code"], "path_code": r["path_code"], "title": r["title"],
                         "owner": {"id": r["owner_id"], "name": r["owner_name"]} if r["owner_id"] else None}
                        if r["entity_type"] == "task" else None,
                "data": r["data"] or {},
            })
            if len(out) >= limit:
                return {"items": out, "next_before": out[-1]["id"]}
        if len(rows) < 200:
            break
    return {"items": out, "next_before": None}
