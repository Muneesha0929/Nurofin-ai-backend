"""The live bus: Postgres announces every committed event; each API process listens once and fans
the event out to the screens connected to it, filtered by `policy.can_see_event`.

    change + event row (one transaction) ──commit──▶ NOTIFY cos_events '<event id>'
        ──▶ every API process (LISTEN) ──▶ loads the event + current task/message ──▶ each allowed screen

Why it can't lose updates:
  * the event row is written in the same transaction as the change;
  * every message carries its event id; a reconnecting screen sends Last-Event-ID and `replay()`
    sends everything it missed (or "resync" if it was away too long);
  * a screen that can't keep up is told to resync instead of silently dropping messages;
  * messages carry the CURRENT task, so getting one twice is harmless.

Swapping Postgres for Redis later means replacing `_listen()` only.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import clock, messages, policy, snapshot
from app.engine.events import CHANNEL
from app.engine.policy import Actor

log = logging.getLogger("cos.bus")

QUEUE_SIZE = 500
REPLAY_MAX = 1000
REPLAY_WINDOW = timedelta(hours=24)
# Ids are handed out before commit, so a slightly older id can commit slightly later. Replaying a
# little before Last-Event-ID closes that gap; duplicates are harmless (messages carry current state).
REPLAY_OVERLAP = 200


@dataclass(eq=False)
class Subscriber:
    actor: Actor
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE))
    overflowed: bool = False

    def offer(self, message: dict) -> None:
        if self.overflowed:
            return
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            self.overflowed = True
            # make room for one control message; the screen reloads and continues from there
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait({"type": "resync", "reason": "too_far_behind"})


@dataclass
class Outgoing:
    """One event ready to send, plus the raw task row so each viewer can be checked against it."""
    base: dict
    task_row: dict | None
    message_id: int | None


async def build(db: AsyncSession, event_rows: list[dict]) -> list[Outgoing]:
    """Event rows -> outgoing messages with the CURRENT task attached. One extra query in total."""
    task_ids = [e["entity_id"] for e in event_rows if e["entity_type"] == "task"]
    tasks = await snapshot.by_ids(db, task_ids) if task_ids else {}
    out = []
    for e in event_rows:
        base = {
            "id": e["id"], "type": e["type"], "at": e["at"].isoformat(), "actor_id": e["actor_id"],
            "source": e["source"], "data": e["data"] or {},
            "scope": {"all": e["scope_all"], "depts": list(e["scope_depts"] or []), "users": list(e["scope_users"] or [])},
        }
        is_task = e["entity_type"] == "task"
        out.append(Outgoing(base, tasks.get(e["entity_id"]) if is_task else None,
                            e["entity_id"] if e["entity_type"] == "message" else None))
    return out


async def render_for(db: AsyncSession, actor: Actor, o: Outgoing) -> dict | None:
    """What this viewer receives for this event, or None if it isn't theirs to see."""
    ev = {"scope_all": o.base["scope"]["all"], "scope_depts": o.base["scope"]["depts"],
          "scope_users": o.base["scope"]["users"], "actor_id": o.base["actor_id"], "type": o.base["type"]}
    msg = dict(o.base)
    if o.task_row is not None:
        # a task event goes to whoever may see the task as it is NOW (open team, private, handed over)
        if policy.can_view(actor, o.task_row) or (o.task_row["is_deleted"] and policy.can_see_event(actor, ev)):
            msg["task"] = snapshot.public(o.task_row)
        elif policy.can_see_event(actor, ev):
            # it was theirs a moment ago (handed over, or made private): tell the screen to drop it,
            # without showing what it now says
            msg["task"] = {"id": o.task_row["id"], "code": o.task_row["code"], "out_of_view": True}
            msg["data"] = {}
        else:
            return None
    elif not policy.can_see_event(actor, ev):
        return None
    if o.message_id is not None:
        found = await messages.load(db, actor, ids=[o.message_id], include_deleted=True)
        if not found:
            return None
        msg["message_id"] = o.message_id
        msg["message"] = found[0]
    return msg


_EVENT_COLS = "id, at, actor_id, type, entity_type, entity_id, scope_all, scope_depts, scope_users, source, data"


async def replay(db: AsyncSession, actor: Actor, last_id: int) -> tuple[list[dict], bool]:
    """Everything after `last_id` this actor may see. Returns (messages, needs_resync)."""
    oldest = (await db.execute(sa.text(
        "SELECT min(id) FROM cos_event WHERE at >= :since"), {"since": clock.now() - REPLAY_WINDOW})).scalar()
    if oldest is None or last_id < oldest - 1:
        newest = (await db.execute(sa.text("SELECT max(id) FROM cos_event"))).scalar() or 0
        if last_id >= newest:
            return [], False
        return [], True
    rows = (await db.execute(sa.text(
        f"SELECT {_EVENT_COLS} FROM cos_event WHERE id > :from ORDER BY id LIMIT :lim"
    ), {"from": max(0, last_id - REPLAY_OVERLAP), "lim": REPLAY_MAX + REPLAY_OVERLAP + 1})).mappings().all()
    newer = [r for r in rows if r["id"] > last_id]
    if len(newer) > REPLAY_MAX:
        return [], True
    out = []
    for o in await build(db, [dict(r) for r in rows]):
        m = await render_for(db, actor, o)
        if m is not None:
            out.append(m)
    return out, False


class LiveBus:
    def __init__(self, conninfo: str, session_factory):
        self.conninfo = conninfo
        self.session_factory = session_factory
        self.subscribers: set[Subscriber] = set()
        self._task: asyncio.Task | None = None
        self._pending: asyncio.Queue = asyncio.Queue()
        self.connected = asyncio.Event()

    # ---- lifecycle
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="cos-live-bus")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        for s in list(self.subscribers):
            s.offer({"type": "bye"})

    # ---- subscribers
    def subscribe(self, actor: Actor) -> Subscriber:
        sub = Subscriber(actor)
        self.subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        self.subscribers.discard(sub)

    # ---- internals
    async def _run(self) -> None:
        dispatcher = asyncio.create_task(self._dispatch())
        try:
            backoff = 1
            while True:
                try:
                    await self._listen()
                    backoff = 1
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # database restart, network blip
                    self.connected.clear()
                    log.warning("live bus lost its database connection (%s); retrying in %ss", exc, backoff)
                    # anything could have been missed while we were down: tell every screen to catch up
                    for s in list(self.subscribers):
                        s.offer({"type": "resync", "reason": "server_reconnected"})
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30)
        finally:
            dispatcher.cancel()

    async def _listen(self) -> None:
        import psycopg

        async with await psycopg.AsyncConnection.connect(self.conninfo, autocommit=True) as conn:
            await conn.execute(f"LISTEN {CHANNEL}")
            self.connected.set()
            log.info("live bus listening on %s", CHANNEL)
            async for note in conn.notifies():
                try:
                    self._pending.put_nowait(int(note.payload))
                except ValueError:
                    continue

    async def _dispatch(self) -> None:
        """Batch whatever arrived together into one load, then fan out."""
        while True:
            ids = [await self._pending.get()]
            while not self._pending.empty() and len(ids) < 500:
                ids.append(self._pending.get_nowait())
            if not self.subscribers:
                continue
            try:
                await self._deliver(ids)
            except Exception:
                log.exception("live bus could not deliver events %s", ids[:5])
                for s in list(self.subscribers):
                    s.offer({"type": "resync", "reason": "delivery_error"})

    async def _deliver(self, ids: list[int]) -> None:
        async with self.session_factory() as db:
            rows = (await db.execute(sa.text(
                f"SELECT {_EVENT_COLS} FROM cos_event WHERE id = ANY(:ids) ORDER BY id"), {"ids": ids})).mappings().all()
            for o in await build(db, [dict(r) for r in rows]):
                for sub in list(self.subscribers):
                    m = await render_for(db, sub.actor, o)
                    if m is not None:
                        sub.offer(m)


def sse(msg: dict) -> str:
    """One Server-Sent Events frame."""
    head = f"id: {msg['id']}\n" if "id" in msg else ""
    return f"{head}event: {msg['type']}\ndata: {json.dumps(msg, default=str)}\n\n"


bus: LiveBus | None = None
