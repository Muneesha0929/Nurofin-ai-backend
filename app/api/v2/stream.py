"""Live updates over Server-Sent Events.

    1. POST /api/v2/stream/ticket   (normal login header)  -> {"ticket": "..."}   valid 60 s, use once
    2. GET  /api/v2/stream?ticket=...   (EventSource can't send headers; the ticket keeps the real
       login token out of URLs and logs)

Each frame: `id: <event id>`, `event: <type>`, `data: <json>`. The browser's EventSource resends
the last id as Last-Event-ID when it reconnects; we replay what it missed, or send `resync`
(reload the screen) if it was away too long. A heartbeat comment goes out every 25 s so proxies
keep the connection open. `X-Accel-Buffering: no` stops nginx from buffering the stream.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from jose import JWTError, jwt

from app.api.v2.deps import get_actor
from app.core.config import settings
from app.db.session import SessionLocal
from app.engine import bus as bus_mod
from app.engine import policy, runtime
from app.engine.errors import Forbidden, NotReady
from app.engine.policy import Actor

router = APIRouter()

TICKET_SECONDS = 60
HEARTBEAT_SECONDS = 25
REFRESH_ACTOR_SECONDS = 120   # pick up department/role changes without a reconnect

_used: dict[str, float] = {}   # one-use tickets, per process (a ticket is also only valid for 60 s)


def _sweep_used() -> None:
    now = time.time()
    for k in [k for k, exp in _used.items() if exp < now]:
        _used.pop(k, None)


@router.post("/stream/ticket")
async def ticket(actor: Actor = Depends(get_actor)):
    exp = datetime.now(timezone.utc) + timedelta(seconds=TICKET_SECONDS)
    token = jwt.encode({"sub": str(actor.id), "typ": "cos_stream", "jti": uuid.uuid4().hex, "exp": exp},
                       settings.SECRET_KEY, algorithm="HS256")
    return {"ticket": token, "expires_in": TICKET_SECONDS}


def _redeem(token: str) -> int:
    try:
        claims = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
    except JWTError:
        raise Forbidden("This live-updates ticket is invalid or has expired. Ask for a new one.")
    if claims.get("typ") != "cos_stream":
        raise Forbidden("Not a live-updates ticket.")
    _sweep_used()
    jti = claims.get("jti", "")
    if jti in _used:
        raise Forbidden("This live-updates ticket was already used. Ask for a new one.")
    _used[jti] = float(claims["exp"])
    return int(claims["sub"])


@router.get("/stream")
async def stream(request: Request, ticket: str = Query(...),
                 last_event_id: str | None = Header(None, alias="Last-Event-ID"),
                 last: int | None = Query(None, description="same as Last-Event-ID, for the first connect")):
    if not runtime.state["ready"] or bus_mod.bus is None:
        raise NotReady("Live updates are not running.")
    user_id = _redeem(ticket)
    async with SessionLocal() as db:
        actor = await policy.load_actor(db, user_id)
    if actor is None:
        raise Forbidden("This account is not active.")
    start_from = None
    for v in (last_event_id, last):
        try:
            start_from = int(v) if v not in (None, "") else start_from
        except ValueError:
            pass

    live = bus_mod.bus
    sub = live.subscribe(actor)   # subscribe BEFORE replaying, so nothing falls in between

    async def frames():
        try:
            yield f"retry: 3000\n: hello {actor.name}\n\n"
            if start_from is not None:
                async with SessionLocal() as db:
                    missed, resync = await bus_mod.replay(db, actor, start_from)
                if resync:
                    yield bus_mod.sse({"type": "resync", "reason": "away_too_long"})
                for m in missed:
                    yield bus_mod.sse(m)
            last_refresh = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_SECONDS)
                    yield bus_mod.sse(msg)
                    if msg.get("type") in ("resync", "bye") and sub.overflowed:
                        break   # the screen reloads and reconnects with a clean queue
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                if time.monotonic() - last_refresh > REFRESH_ACTOR_SECONDS:
                    async with SessionLocal() as db:
                        fresh = await policy.load_actor(db, actor.id)
                    if fresh is None:
                        yield bus_mod.sse({"type": "bye", "reason": "account_inactive"})
                        break
                    sub.actor = fresh
                    last_refresh = time.monotonic()
        finally:
            live.unsubscribe(sub)

    return StreamingResponse(frames(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })
