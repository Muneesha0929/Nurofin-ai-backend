"""/api/v2: thin HTTP layer over app.engine. No business rules or permission checks here."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.api.v2.deps import get_actor
from app.engine import auth, clock, messages, policy, reads, tasks
from app.engine.policy import Actor

router = APIRouter()
Db = Depends(deps.get_db)
Me = Depends(get_actor)


# --------------------------------------------------------------------------- bodies

class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = None
    owner_id: Optional[int] = None
    plan_date: Optional[date] = None
    start_date: Optional[date] = None
    due_date: Optional[date] = None
    estimate_minutes: Optional[int] = Field(default=None, ge=0, le=100000)
    priority: Optional[str] = None
    parent_code: Optional[str] = None
    sort_key: Optional[float] = None
    private: bool = False
    client_key: Optional[str] = Field(default=None, max_length=100)
    objective_id: Optional[int] = None      # put it under PROD-1.2 (it gets the next code there)
    dept_id: Optional[int] = None           # put it straight into a department (its head gets it unless owner_id)
    plan_start: Optional[str] = Field(default=None, max_length=5)   # "11:00"
    plan_end: Optional[str] = Field(default=None, max_length=5)


class TaskPatch(BaseModel):
    version: int
    reason: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    plan_date: Optional[date] = None
    start_date: Optional[date] = None
    due_date: Optional[date] = None
    estimate_minutes: Optional[int] = Field(default=None, ge=0, le=100000)
    sort_key: Optional[float] = None


class Reason(BaseModel):
    reason: Optional[str] = None


class Move(BaseModel):
    to: Optional[date] = None
    reason: str


class Handover(BaseModel):
    to_user_id: int
    reason: str


class Complete(BaseModel):
    at: Optional[datetime] = None


class StateBody(BaseModel):
    state: Literal["not_started", "in_progress", "paused", "completed"]


class SessionIn(BaseModel):
    started_at: datetime
    ended_at: datetime
    user_id: Optional[int] = None
    note: Optional[str] = None


class SessionPatch(BaseModel):
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None


class CommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


class ChecklistIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)


class ChecklistPatch(BaseModel):
    done: Optional[bool] = None
    title: Optional[str] = None


class CameUp(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    since: datetime
    until: Optional[datetime] = None
    move_codes: list[str] = []
    priority: Optional[str] = None
    client_key: Optional[str] = Field(default=None, max_length=100)


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)
    to_all: bool = False
    dept_ids: list[int] = []
    user_ids: list[int] = []
    task_code: Optional[str] = None
    parent_id: Optional[int] = None
    important: bool = False


class PinIn(BaseModel):
    kind: Literal["user", "task"]
    target_id: int
    pinned: bool = True


# --------------------------------------------------------------------------- screen reads

class PriorityIn(BaseModel):
    priority: Optional[str] = None          # "P1" | "P2" | "P3" | null to clear
    note: Optional[str] = Field(default=None, max_length=300)
    version: Optional[int] = None


class PlanIn(BaseModel):
    model_config = {"populate_by_name": True}
    codes: list[str] = Field(min_length=1, max_length=50)
    day: Optional[date] = Field(default=None, alias="date")
    start: Optional[str] = Field(default=None, max_length=5)
    end: Optional[str] = Field(default=None, max_length=5)
    reason: Optional[str] = Field(default=None, max_length=500)


class ObjectiveIn(BaseModel):
    objective_id: Optional[int] = None
    version: Optional[int] = None


class ObjectivePriorityIn(BaseModel):
    priority: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=300)


class PrivateIn(BaseModel):
    private: bool
    version: Optional[int] = None


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)


class PasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(max_length=200)


class LogoutIn(BaseModel):
    everywhere: bool = False


# --------------------------------------------------------------------------- sign-in

@router.post("/auth/login")
async def login(body: LoginIn, request: Request, db: AsyncSession = Db):
    from app.engine import runtime
    from app.engine.errors import NotReady
    if not runtime.state["ready"]:
        raise NotReady("Chief of Staff 2.0 is starting up. Try again in a moment.")
    ip = request.client.host if request.client else None
    return await auth.login(db, body.email, body.password, ip=ip, user_agent=request.headers.get("user-agent"))


@router.post("/auth/logout")
async def logout(request: Request, body: LogoutIn = LogoutIn(), actor: Actor = Me, db: AsyncSession = Db):
    return await auth.logout(db, actor, request.state.cos_sid, everywhere=body.everywhere)


@router.post("/auth/password")
async def change_password(body: PasswordIn, request: Request, actor: Actor = Me, db: AsyncSession = Db):
    return await auth.change_password(db, actor, request.state.cos_sid, body.current_password, body.new_password)


@router.post("/people/{user_id}/reset-password")
async def reset_password(user_id: int, actor: Actor = Me, db: AsyncSession = Db):
    return await auth.reset_password(db, actor, user_id)


@router.get("/me")
async def me(request: Request, actor: Actor = Me):
    warnings = []
    if actor.is_director and auth.secret_is_default():
        warnings.append("The server's SECRET_KEY is still the default. Anyone who knows it can sign in as anyone. "
                        "Set a long random SECRET_KEY in the server's .env.")
    return {"id": actor.id, "name": actor.name, "email": actor.email, "role": actor.role,
            "is_director": actor.is_director, "is_hod": actor.is_hod,
            "dept_ids": sorted(actor.member_of), "leads": sorted(actor.leads),
            "can": {"runway": policy.can_see_runway(actor), "set_priority": actor.is_director or actor.is_hod,
                    "message_everyone": actor.is_director, "reset_passwords": actor.is_director},
            "open_team": policy.open_team(), "must_change_password": request.state.cos_must_change,
            "warnings": warnings, "today": clock.today().isoformat()}


@router.get("/priorities")
async def priorities(mine: bool = False, actor: Actor = Me, db: AsyncSession = Db):
    return await reads.priorities(db, actor, mine)


@router.get("/activity")
async def activity(before: Optional[int] = None, limit: int = Query(40, ge=1, le=100),
                   actor: Actor = Me, db: AsyncSession = Db):
    return await reads.activity(db, actor, before, limit)


@router.post("/tasks/{code}/priority")
async def set_priority(code: str, body: PriorityIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.set_priority(db, actor, code, body.priority, body.note, body.version)


@router.post("/plan")
async def plan(body: PlanIn, actor: Actor = Me, db: AsyncSession = Db):
    """Drop or stretch tasks on the day timeline. Same start and end = one block."""
    return {"tasks": await tasks.schedule(db, actor, body.codes, body.day, body.start, body.end, body.reason)}


@router.post("/tasks/{code}/objective")
async def set_objective(code: str, body: ObjectiveIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.set_objective(db, actor, code, body.objective_id, body.version)


@router.post("/objectives/{objective_id}/priority")
async def objective_priority(objective_id: int, body: ObjectivePriorityIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.set_objective_priority(db, actor, objective_id, body.priority, body.note)


@router.get("/tree")
async def tree(actor: Actor = Me, db: AsyncSession = Db):
    """Departments and this quarter's objectives, for picking where a task goes."""
    return await reads.tree(db, actor)


@router.post("/tasks/{code}/priority/ack")
async def ack_priority(code: str, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.acknowledge_priority(db, actor, code)


@router.post("/tasks/{code}/private")
async def set_private(code: str, body: PrivateIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.set_private(db, actor, code, body.private, body.version)


@router.get("/me/day")
async def my_day(date_: Optional[date] = Query(None, alias="date"), actor: Actor = Me, db: AsyncSession = Db):
    return await reads.my_day(db, actor, date_)


@router.get("/team/today")
async def team_today(dept: Optional[int] = None, date_: Optional[date] = Query(None, alias="date"),
                     actor: Actor = Me, db: AsyncSession = Db):
    return await reads.team_today(db, actor, dept, date_)


@router.get("/calendar")
async def calendar(view: Literal["day", "week", "month"] = "week", date_: Optional[date] = Query(None, alias="date"),
                   person: Optional[int] = None, dept: Optional[int] = None, actor: Actor = Me, db: AsyncSession = Db):
    return await reads.calendar(db, actor, view, date_ or clock.today(), person, dept)


@router.get("/sheet")
async def sheet(state: Optional[str] = None, owner: Optional[int] = None, dept: Optional[int] = None,
                q: Optional[str] = None, late: bool = False, came_up: Optional[bool] = None,
                cursor: Optional[str] = None, limit: int = Query(100, ge=1, le=200),
                actor: Actor = Me, db: AsyncSession = Db):
    return await reads.sheet(db, actor, state=state, owner_id=owner, dept_id=dept, q=q, late_only=late,
                             came_up=came_up, cursor=cursor, limit=limit)


@router.get("/search")
async def search(q: str = "", actor: Actor = Me, db: AsyncSession = Db):
    return await reads.search(db, actor, q)


@router.get("/people")
async def people(dept: Optional[int] = None, actor: Actor = Me, db: AsyncSession = Db):
    return {"people": await reads.people(db, actor, dept), "departments": await reads.departments(db, actor)}


@router.get("/tasks/{code}")
async def task_detail(code: str, actor: Actor = Me, db: AsyncSession = Db):
    return await reads.task_detail(db, actor, code)


# --------------------------------------------------------------------------- task actions

@router.post("/tasks", status_code=201)
async def create_task(body: TaskCreate, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.create(db, actor, body.model_dump())


@router.patch("/tasks/{code}")
async def edit_task(code: str, body: TaskPatch, actor: Actor = Me, db: AsyncSession = Db):
    changes = body.model_dump(exclude_unset=True, exclude={"version", "reason"})
    return await tasks.update(db, actor, code, body.version, changes, body.reason)


@router.delete("/tasks/{code}")
async def delete_task(code: str, body: Optional[Reason] = None, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.delete(db, actor, code, body.reason if body else None)


@router.post("/tasks/{code}/start")
async def start(code: str, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.start(db, actor, code)


@router.post("/tasks/{code}/pause")
async def pause(code: str, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.pause(db, actor, code)


@router.post("/tasks/{code}/complete")
async def complete(code: str, body: Optional[Complete] = None, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.complete(db, actor, code, body.at if body else None)


@router.post("/tasks/{code}/reopen")
async def reopen(code: str, body: Optional[Reason] = None, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.reopen(db, actor, code, body.reason if body else None)


@router.post("/tasks/{code}/state")
async def set_state(code: str, body: StateBody, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.set_state(db, actor, code, body.state)


@router.post("/tasks/{code}/move")
async def move(code: str, body: Move, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.move(db, actor, code, body.to, body.reason)


@router.post("/tasks/{code}/handover")
async def handover(code: str, body: Handover, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.handover(db, actor, code, body.to_user_id, body.reason)


@router.post("/tasks/{code}/block")
async def block(code: str, body: Reason, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.block(db, actor, code, body.reason)


@router.post("/tasks/{code}/unblock")
async def unblock(code: str, body: Optional[Reason] = None, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.unblock(db, actor, code, body.reason if body else None)


@router.post("/tasks/{code}/sessions", status_code=201)
async def add_session(code: str, body: SessionIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.add_session(db, actor, code, body.started_at, body.ended_at, body.user_id, body.note)


@router.patch("/sessions/{session_id}")
async def edit_session(session_id: int, body: SessionPatch, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.edit_session(db, actor, session_id, body.started_at, body.ended_at)


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: int, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.delete_session(db, actor, session_id)


@router.post("/tasks/{code}/comments", status_code=201)
async def comment(code: str, body: CommentIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.comment(db, actor, code, body.text)


@router.post("/tasks/{code}/checklist", status_code=201)
async def checklist_add(code: str, body: ChecklistIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.checklist_add(db, actor, code, body.title)


@router.patch("/tasks/{code}/checklist/{item_id}")
async def checklist_set(code: str, item_id: int, body: ChecklistPatch, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.checklist_set(db, actor, code, item_id, done=body.done, title=body.title)


@router.delete("/tasks/{code}/checklist/{item_id}")
async def checklist_remove(code: str, item_id: int, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.checklist_set(db, actor, code, item_id, remove=True)


@router.post("/came-up", status_code=201)
async def came_up(body: CameUp, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.came_up(db, actor, title=body.title, since=body.since, until=body.until,
                               move_codes=body.move_codes, priority=body.priority, client_key=body.client_key)


@router.post("/pins")
async def pin(body: PinIn, actor: Actor = Me, db: AsyncSession = Db):
    return await tasks.pin(db, actor, body.kind, body.target_id, body.pinned)


# --------------------------------------------------------------------------- messages

@router.get("/messages")
async def list_messages(before: Optional[int] = None, unread: bool = False,
                        limit: int = Query(50, ge=1, le=200), actor: Actor = Me, db: AsyncSession = Db):
    rows = await messages.load(db, actor, before_id=before, unread_only=unread, limit=limit)
    return {"messages": rows, "next_before": rows[-1]["id"] if len(rows) == limit else None}


@router.post("/messages", status_code=201)
async def post_message(body: MessageIn, actor: Actor = Me, db: AsyncSession = Db):
    return await messages.post(db, actor, body=body.body, to_all=body.to_all, dept_ids=body.dept_ids,
                               user_ids=body.user_ids, task_code=body.task_code, parent_id=body.parent_id,
                               important=body.important)


@router.post("/messages/{message_id}/read")
async def read_message(message_id: int, actor: Actor = Me, db: AsyncSession = Db):
    return await messages.mark_read(db, actor, message_id)


@router.delete("/messages/{message_id}")
async def withdraw_message(message_id: int, actor: Actor = Me, db: AsyncSession = Db):
    return await messages.withdraw(db, actor, message_id)
