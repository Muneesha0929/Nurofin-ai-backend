"""Startup wiring: apply the engine schema, start the live bus. Called from app.main's lifespan."""
from __future__ import annotations

import logging

from app.engine import bus as bus_mod
from app.engine import schema

log = logging.getLogger("cos.engine")

state = {"ready": False, "error": None, "applied": []}


async def apply_schema(engine) -> None:
    try:
        async with engine.begin() as conn:
            applied = await conn.run_sync(schema.apply)
        state.update(ready=True, error=None, applied=applied)
        from app.engine import auth
        if auth.secret_is_default():
            print("WARNING Chief of Staff 2.0: SECRET_KEY is the default. Set a long random one in .env before going live.")
        print(f"Chief of Staff 2.0 engine: schema ready{' (applied: ' + ', '.join(applied) + ')' if applied else ''}")
    except Exception as exc:  # the old pages keep working; /api/v2 answers 503 until this is fixed
        state.update(ready=False, error=str(exc))
        print(f"Chief of Staff 2.0 engine: SCHEMA NOT APPLIED, /api/v2 is off: {exc}")


def conninfo_from(sqlalchemy_url: str) -> str:
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://", "postgres://"):
        if sqlalchemy_url.startswith(prefix):
            return "postgresql://" + sqlalchemy_url[len(prefix):]
    return sqlalchemy_url


def start_bus(sqlalchemy_url: str, session_factory) -> None:
    if not state["ready"]:
        return
    bus_mod.bus = bus_mod.LiveBus(conninfo_from(sqlalchemy_url), session_factory)
    bus_mod.bus.start()


async def stop_bus() -> None:
    if bus_mod.bus:
        await bus_mod.bus.stop()
        bus_mod.bus = None
