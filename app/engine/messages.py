"""Messages: sir writes, the team receives it live and marks it seen; sir sees who has seen it.

A message goes to everyone, to departments and/or to people. A reply goes to the same audience
plus the person who wrote the original. Messages are never edited; they can be withdrawn.
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import clock, events, policy, snapshot
from app.engine.errors import Forbidden, Invalid, NotFound
from app.engine.policy import Actor

PAGE = 50


def _iso(v):
    return v.isoformat() if v else None


async def _director_ids(db: AsyncSession) -> set[int]:
    rows = await db.execute(sa.text(
        'SELECT id FROM "user" WHERE role = ANY(:r) AND COALESCE(is_active, true) AND NOT COALESCE(is_deleted, false)'
    ), {"r": sorted(policy.DIRECTOR_ROLES)})
    return {r[0] for r in rows}


async def post(db: AsyncSession, actor: Actor, *, body: str, to_all: bool = False, dept_ids=(), user_ids=(),
               task_code: str | None = None, parent_id: int | None = None, important: bool = False) -> dict:
    body = (body or "").strip()
    if not body:
        raise Invalid("Write something first.", field="body")
    depts, users = {int(d) for d in dept_ids}, {int(u) for u in user_ids}

    task_id = None
    if task_code:
        task = await snapshot.by_code(db, task_code)
        if not task or not policy.can_view(actor, task):
            raise Invalid("Task not found.", field="task_code")
        task_id = task["id"]

    if parent_id is not None:
        where, params = policy.message_scope_sql(actor)
        parent = (await db.execute(sa.text(
            f"SELECT id, author_id, to_all, to_depts, to_users, task_id FROM cos_message m "
            f"WHERE m.id = :p AND NOT m.is_deleted AND {where}"), {"p": parent_id, **params})).mappings().first()
        if not parent:
            raise NotFound("That message doesn't exist.")
        to_all, depts = parent["to_all"], set(parent["to_depts"])
        users = set(parent["to_users"]) | {parent["author_id"]}
        task_id = task_id or parent["task_id"]
    else:
        if not (to_all or depts or users):
            raise Invalid("Choose who should get it.", field="to")
        if not policy.can_message(actor, to_all=to_all, dept_ids=depts, user_ids=users,
                                  director_ids=await _director_ids(db)):
            raise Forbidden("You can't send a message to that group.")

    row = (await db.execute(sa.text("""
        INSERT INTO cos_message (author_id, parent_id, task_id, body, important, to_all, to_depts, to_users, created_at)
        VALUES (:a, :p, :t, :b, :imp, :all, :depts, :users, :now) RETURNING id
    """), {"a": actor.id, "p": parent_id, "t": task_id, "b": body[:5000], "imp": bool(important),
           "all": bool(to_all), "depts": sorted(depts), "users": sorted(users), "now": clock.now()})).first()
    mid = row[0]
    # the author has obviously seen their own message
    await db.execute(sa.text("INSERT INTO cos_message_read (message_id, user_id, read_at) VALUES (:m, :u, :now)"),
                     {"m": mid, "u": actor.id, "now": clock.now()})
    await events.record(db, actor, "message.posted", "message", mid, everyone=bool(to_all),
                        depts=depts, users=users | {actor.id}, data={"parent_id": parent_id})
    await db.commit()
    return (await load(db, actor, ids=[mid]))[0]


async def mark_read(db: AsyncSession, actor: Actor, message_id: int) -> dict:
    where, params = policy.message_scope_sql(actor)
    m = (await db.execute(sa.text(
        f"SELECT id, author_id, to_all, to_depts, to_users FROM cos_message m WHERE m.id = :i AND NOT m.is_deleted AND {where}"
    ), {"i": message_id, **params})).mappings().first()
    if not m:
        raise NotFound("That message doesn't exist.")
    inserted = (await db.execute(sa.text(
        "INSERT INTO cos_message_read (message_id, user_id, read_at) VALUES (:m, :u, :now) ON CONFLICT DO NOTHING"
    ), {"m": message_id, "u": actor.id, "now": clock.now()})).rowcount
    if inserted:
        # only the author (and directors) need to see "seen by" change live
        await events.record(db, actor, "message.read", "message", message_id, users=[m["author_id"], actor.id],
                            data={"user_id": actor.id})
    await db.commit()
    return (await load(db, actor, ids=[message_id]))[0]


async def withdraw(db: AsyncSession, actor: Actor, message_id: int) -> dict:
    m = (await db.execute(sa.text(
        "SELECT id, author_id, to_all, to_depts, to_users FROM cos_message WHERE id = :i AND NOT is_deleted"
    ), {"i": message_id})).mappings().first()
    if not m:
        raise NotFound("That message doesn't exist.")
    if not policy.can_withdraw_message(actor, m["author_id"]):
        raise Forbidden("Only the person who wrote it can withdraw it.")
    await db.execute(sa.text("UPDATE cos_message SET is_deleted = true WHERE id = :i"), {"i": message_id})
    await events.record(db, actor, "message.withdrawn", "message", message_id, everyone=m["to_all"],
                        depts=m["to_depts"], users=set(m["to_users"]) | {m["author_id"]})
    await db.commit()
    return {"id": message_id, "withdrawn": True}


async def load(db: AsyncSession, actor: Actor, *, ids=None, before_id: int | None = None,
               unread_only: bool = False, limit: int = PAGE, include_deleted: bool = False) -> list[dict]:
    """Messages this actor can see, newest first, with who has seen each one. One query."""
    where, params = policy.message_scope_sql(actor)
    conds = [where]
    if not include_deleted:
        conds.append("NOT m.is_deleted")
    if ids is not None:
        conds.append("m.id = ANY(:ids)")
        params["ids"] = [int(i) for i in ids]
    if before_id:
        conds.append("m.id < :before")
        params["before"] = before_id
    if unread_only:
        conds.append("NOT EXISTS (SELECT 1 FROM cos_message_read r WHERE r.message_id = m.id AND r.user_id = :reader)")
    params.update(reader=actor.id, lim=min(int(limit), 200))
    rows = (await db.execute(sa.text(f"""
        SELECT m.id, m.body, m.important, m.to_all, m.to_depts, m.to_users, m.parent_id, m.created_at, m.is_deleted,
               m.author_id, au.full_name AS author_name, t.code AS task_code, t.path_code AS task_path_code, t.title AS task_title,
               EXISTS (SELECT 1 FROM cos_message_read r WHERE r.message_id = m.id AND r.user_id = :reader) AS seen,
               COALESCE((SELECT json_agg(json_build_object('id', r.user_id, 'name', ru.full_name, 'at', r.read_at)
                                         ORDER BY r.read_at)
                         FROM cos_message_read r JOIN "user" ru ON ru.id = r.user_id
                         WHERE r.message_id = m.id AND r.user_id <> m.author_id), '[]') AS seen_by,
               (SELECT count(*) FROM cos_message c WHERE c.parent_id = m.id AND NOT c.is_deleted) AS replies
        FROM cos_message m
        JOIN "user" au ON au.id = m.author_id
        LEFT JOIN task t ON t.id = m.task_id
        WHERE {' AND '.join(conds)}
        ORDER BY m.id DESC LIMIT :lim
    """), params)).mappings().all()
    out = []
    for r in rows:
        receipts = policy.can_see_read_receipts(actor, r["author_id"])
        out.append({
            "id": r["id"], "body": r["body"], "important": r["important"], "parent_id": r["parent_id"],
            "author": {"id": r["author_id"], "name": r["author_name"]},
            "to": {"all": r["to_all"], "dept_ids": list(r["to_depts"]), "user_ids": list(r["to_users"])},
            "task": {"code": r["task_code"], "path_code": r["task_path_code"], "title": r["task_title"]} if r["task_code"] else None,
            "created_at": _iso(r["created_at"]), "seen": r["seen"], "replies": r["replies"],
            "withdrawn": r["is_deleted"],
            # who has seen it: shown to the author and directors only
            "seen_by": r["seen_by"] if receipts else None,
        })
    return out
