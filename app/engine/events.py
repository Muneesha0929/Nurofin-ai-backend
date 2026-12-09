"""Writing events. Call `record()` inside the same transaction as the change it describes.

pg_notify inside a transaction is delivered only when that transaction commits, so a screen can
never hear about a change that was rolled back, and a committed change is always announced.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import clock
from app.engine.policy import Actor

CHANNEL = "cos_events"


def _ids(values: Iterable) -> list[int]:
    return sorted({int(v) for v in values if v is not None})


async def mark_engine_write(db: AsyncSession) -> None:
    """Tell the task trigger this transaction is the engine's (new columns are the truth)."""
    await db.execute(sa.text("SELECT set_config('cos.engine', '1', true)"))


async def record(
    db: AsyncSession,
    actor: Actor | None,
    type: str,
    entity_type: str,
    entity_id: int,
    *,
    depts: Iterable = (),
    users: Iterable = (),
    everyone: bool = False,
    data: dict | None = None,
    source: str = "v2",
) -> int:
    row = (await db.execute(sa.text("""
        INSERT INTO cos_event (at, actor_id, type, entity_type, entity_id, scope_all, scope_depts, scope_users, source, data)
        VALUES (:at, :actor, :type, :et, :eid, :all, :depts, :users, :source, CAST(:data AS jsonb))
        RETURNING id
    """), {
        "at": clock.now(), "actor": actor.id if actor else None, "type": type, "et": entity_type, "eid": entity_id,
        "all": everyone, "depts": _ids(depts), "users": _ids(users), "source": source,
        "data": _json(data or {}),
    })).first()
    await db.execute(sa.text("SELECT pg_notify(:ch, :id)"), {"ch": CHANNEL, "id": str(row[0])})
    return row[0]


def _json(obj) -> str:
    def default(o):
        if isinstance(o, (datetime, date)):
            return o.isoformat()
        raise TypeError(f"not JSON serialisable: {type(o)}")

    return json.dumps(obj, default=default)
