"""Runway (the CEO's cash forecast) on the 2.0 engine.

What is reused, on purpose: the tables (cos_fin_*), the forecast maths (app/services/runway_forecast.py)
and the tested sheet logic of the live Runway page. They already hold Sir's real numbers and match
the sheet he approved; rebuilding them would risk both and gain nothing.

What 2.0 adds:
  * one permission rule (policy.can_see_runway) instead of a page-local check;
  * live updates: every write to a cos_fin_* table, from this API or the old page, becomes ONE
    `runway.changed` event per transaction (database trigger, schema step 7), so every open sheet
    refreshes within a second;
  * the engine's error format.

Other Runway edits (categories, products, clients, import) still go through /api/v1/runway; they
are live too, thanks to the trigger. Move them here as the new screen needs them.
"""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.api.v1.endpoints import runway as sheet
from app.api.v2.deps import get_actor
from app.engine import policy
from app.engine.errors import Conflict, EngineError, Forbidden, NotFound
from app.engine.policy import Actor
from app.schemas.runway import CellsIn, FromMonthIn, RowIn

router = APIRouter(prefix="/runway")


async def runway_actor(actor: Actor = Depends(get_actor)) -> Actor:
    if not policy.can_see_runway(actor):
        raise Forbidden("Only the CEO can see Runway.")
    return actor


Me = Depends(runway_actor)
Db = Depends(deps.get_db)


async def _mark(db: AsyncSession, actor: Actor) -> None:
    """Who made this change, for the live event the trigger writes."""
    await db.execute(sa.text("SELECT set_config('cos.engine', '1', true), set_config('cos.actor', :a, true)"),
                     {"a": str(actor.id)})


def _engine_error(exc: HTTPException) -> EngineError:
    cls = {404: NotFound, 403: Forbidden, 409: Conflict}.get(exc.status_code, EngineError)
    return cls(str(exc.detail))


@router.get("")
async def get_runway(actor: Actor = Me, db: AsyncSession = Db):
    """Everything the sheet shows: lines, months, and the forecast summary. (The first read sets up
    default lines if there are none, so mark it as this person's change.)"""
    await _mark(db, actor)
    return await sheet.everything(db)


@router.post("/cells")
async def save_cells(body: CellsIn, actor: Actor = Me, db: AsyncSession = Db):
    """Typed values, filled ranges, blocks pasted from Excel, undo: many cells in one save."""
    for attempt in (1, 2):
        try:
            await _mark(db, actor)
            await sheet._apply_cells(db, body)
            break
        except IntegrityError:
            await db.rollback()
            if attempt == 2:
                raise Conflict("Two saves crossed. Reload the sheet and try again.")
        except HTTPException as exc:
            await db.rollback()
            raise _engine_error(exc)
    return await sheet.everything(db)


@router.post("/expenses/{eid}/from")
async def expense_from_month(eid: int, body: FromMonthIn, actor: Actor = Me, db: AsyncSession = Db):
    """"From this month on, it's this amount"."""
    await _mark(db, actor)
    try:
        return (await sheet.expense_from_month(eid, body, db, None)).data
    except HTTPException as exc:
        await db.rollback()
        raise _engine_error(exc)


@router.patch("/rows/{kind}/{rid}")
async def edit_row(kind: str, rid: int, body: RowIn, actor: Actor = Me, db: AsyncSession = Db):
    """Rename a line, or move an expense to another category, from the sheet."""
    await _mark(db, actor)
    try:
        return (await sheet.edit_row(kind, rid, body, db, None)).data
    except HTTPException as exc:
        await db.rollback()
        raise _engine_error(exc)
