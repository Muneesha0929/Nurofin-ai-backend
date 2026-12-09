"""How a task looks to the outside world. One shape, used by every screen, every action reply and
every live message, built by ONE query for any number of tasks (never one query per row).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import clock
_SESSIONS = sa.text("""
    LEFT JOIN LATERAL (
        SELECT
            COALESCE(sum(EXTRACT(EPOCH FROM (LEAST(COALESCE(s.ended_at, :now), :now) - s.started_at))) FILTER
                (WHERE LEAST(COALESCE(s.ended_at, :now), :now) > s.started_at), 0)::bigint / 60 AS taken_minutes,
            COALESCE(array_agg(s.user_id) FILTER (WHERE s.ended_at IS NULL), '{}') AS running_user_ids,
            min(s.started_at) FILTER (WHERE s.ended_at IS NULL) AS running_since
        FROM cos_work_session s WHERE s.task_id = t.id AND NOT s.is_deleted
    ) ses ON true
""")

COLUMNS = """
    t.id, t.code, t.title, t.description, t.state, t.blocked, t.blocked_reason, t.blocked_at,
    t.owner_id, ou.full_name AS owner_name, t.assigned_by_id, bu.full_name AS created_by_name,
    t.dept_id, d.name AS dept_name, t.parent_id, pt.code AS parent_code,
    t.plan_date, t.begin_date, t.due_date, t.completed_at, t.estimate_minutes, t.priority_level,
    t.came_up, t.moved_from, t.moved_reason, t.move_count, t.sort_key, t.version,
    t.is_private, t.ceo_priority, t.ceo_priority_set_at, t.ceo_priority_set_by_id, sb.full_name AS priority_by_name,
    t.priority_note, t.priority_from, COALESCE(pf.path_code, pf.code) AS priority_from_code, pf.title AS priority_from_title, t.priority_ack_at,
    t.path_code, t.objective_id, ob.title AS objective_title, ob.department_id AS objective_dept_id,
    cos_objective_code(t.objective_id) AS objective_code, pt.path_code AS parent_path_code, pt.title AS parent_title,
    t.plan_start, t.plan_end, t.priority_from_objective, cos_objective_code(t.priority_from_objective) AS priority_from_objective_code,
    COALESCE(t.is_deleted, false) AS is_deleted, t.created_at, t.updated_at,
    ses.taken_minutes, ses.running_user_ids, ses.running_since
"""

FROM = """
    FROM task t
    LEFT JOIN "user" ou ON ou.id = t.owner_id
    LEFT JOIN "user" bu ON bu.id = t.assigned_by_id
    LEFT JOIN cos_department d ON d.id = t.dept_id
    LEFT JOIN task pt ON pt.id = t.parent_id
    LEFT JOIN "user" sb ON sb.id = t.ceo_priority_set_by_id
    LEFT JOIN task pf ON pf.id = t.priority_from
    LEFT JOIN cos_objective ob ON ob.id = t.objective_id
"""


def base_sql(where: str, order: str = "t.id", limit: int | None = None) -> str:
    sql = f"SELECT {COLUMNS} {FROM} {_SESSIONS.text} WHERE {where} ORDER BY {order}"
    return sql + (f" LIMIT {int(limit)}" if limit else "")


async def load(db: AsyncSession, where: str, params: dict | None = None, *, order: str = "t.id",
               limit: int | None = None, include_deleted: bool = False) -> list[dict]:
    if not include_deleted:
        where = f"({where}) AND NOT COALESCE(t.is_deleted, false)"
    p = {"now": clock.now(), **(params or {})}
    rows = (await db.execute(sa.text(base_sql(where, order, limit)), p)).mappings().all()
    return [dict(r) for r in rows]


async def by_ids(db: AsyncSession, ids, include_deleted: bool = True) -> dict[int, dict]:
    ids = sorted({int(i) for i in ids})
    if not ids:
        return {}
    rows = await load(db, "t.id = ANY(:ids)", {"ids": ids}, include_deleted=include_deleted)
    return {r["id"]: r for r in rows}


async def by_code(db: AsyncSession, code: str, *, for_update: bool = False) -> dict | None:
    """The raw task row for permission checks and writes (locks it when writing)."""
    # the internal key (T123) first; otherwise a path code (PROD-1.2.3) that people type. A path code is
    # numbered inside a quarter, so the same one can exist in an old quarter: open and newest wins.
    sql = ("SELECT id, code, path_code, title, state, blocked, owner_id, assigned_by_id, dept_id, plan_date, due_date, "
           "begin_date, completed_at, version, came_up, is_private, priority_level, ceo_priority, parent_id, "
           "priority_from_objective, objective_id, plan_start, plan_end, estimate_minutes, "
           "COALESCE(is_deleted, false) AS is_deleted "
           "FROM task WHERE upper(code) = upper(:c) OR upper(path_code) = upper(:c) "
           "ORDER BY (upper(code) = upper(:c)) DESC, COALESCE(is_deleted, false), (state = 'completed'), id DESC LIMIT 1"
           ) + (" FOR UPDATE" if for_update else "")
    row = (await db.execute(sa.text(sql), {"c": code.strip()})).mappings().first()
    return dict(row) if row else None


def _iso(v: Any):
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def public(row: dict) -> dict:
    """The JSON shape of a task."""
    today = clock.today()
    due = row["due_date"]
    late_days = (today - due).days if due and row["state"] != "completed" and due < today else 0
    return {
        "id": row["id"],
        "code": row["code"],
        "path_code": row["path_code"],
        "title": row["title"],
        "description": row["description"],
        "state": row["state"],
        "blocked": bool(row["blocked"]),
        "blocked_reason": row["blocked_reason"],
        "owner": {"id": row["owner_id"], "name": row["owner_name"]} if row["owner_id"] else None,
        "created_by": {"id": row["assigned_by_id"], "name": row["created_by_name"]} if row["assigned_by_id"] else None,
        "dept": {"id": row["dept_id"], "name": row["dept_name"]} if row["dept_id"] else None,
        "parent_code": row["parent_code"],
        "parent": {"code": row["parent_code"], "path_code": row["parent_path_code"], "title": row["parent_title"]}
                  if row["parent_code"] else None,
        "objective": {"id": row["objective_id"], "code": row["objective_code"], "title": row["objective_title"]}
                     if row["objective_id"] else None,
        "slot": {"start": row["plan_start"].strftime("%H:%M"),
                 "end": row["plan_end"].strftime("%H:%M") if row["plan_end"] else None} if row["plan_start"] else None,
        "plan_date": _iso(row["plan_date"]),
        "start_date": _iso(row["begin_date"]),
        "due_date": _iso(row["due_date"]),
        "completed_at": _iso(row["completed_at"]),
        "estimate_minutes": row["estimate_minutes"],
        "taken_minutes": int(row["taken_minutes"] or 0),
        "priority": f"P{row['priority_level']}" if row["priority_level"] else None,
        "priority_info": {
            "by_sir": bool(row["ceo_priority"]),
            "set_by": {"id": row["ceo_priority_set_by_id"], "name": row["priority_by_name"]}
                      if row["ceo_priority"] and row["ceo_priority_set_by_id"] else None,
            "set_at": _iso(row["ceo_priority_set_at"]) if row["ceo_priority"] else None,
            "note": row["priority_note"],
            "inherited_from": row["priority_from_code"] or row["priority_from_objective_code"],
            "inherited_title": row["priority_from_title"],
            "from_objective": row["priority_from_objective_code"],
            "acknowledged_at": _iso(row["priority_ack_at"]),
        } if row["priority_level"] else None,
        "private": bool(row["is_private"]),
        "came_up": bool(row["came_up"]),
        "moved": {"from": _iso(row["moved_from"]), "reason": row["moved_reason"], "count": row["move_count"]}
                 if row["moved_reason"] else None,
        "running_user_ids": list(row["running_user_ids"] or []),
        "running_since": _iso(row["running_since"]),
        "late_days": late_days,
        "sort_key": row["sort_key"],
        "version": row["version"],
        "deleted": bool(row["is_deleted"]),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }
