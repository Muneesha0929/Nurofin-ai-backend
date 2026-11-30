"""CEO priorities on objectives and tasks: who has to be told, and when the pop-up shows again.

GET  /priorities/mine   the open, prioritised objectives and tasks that concern me (the CEO sees all of them, never a pop-up)
POST /priorities/seen   I have read these: stop popping them up (P1 comes back every new day, P2 / P3 only when the priority changes)

The CEO sets a priority with:
  PUT /department-targets/objectives/{id} {"priority": "P1" | "P2" | "P3" | null}
  PUT /workcenter/{task_id}?ceo_priority=P1|P2|P3|""
"""
from datetime import date
from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api import deps
from app.api.v1.endpoints.department_targets import (
    PRIORITY_RANK,
    build_tree,
    objectives_for,
    priority_recipients,
    tasks_for,
    user_brief,
)
from app.core.responses import APIResponse, success_response
from app.models.department_target import (
    DepartmentObjective,
    PrioritySeen,
    TargetDepartment,
    TaskPrioritySeen,
)
from app.models.task import Task, TaskStatusEnum
from app.models.user import User
from app.services import cos_codes
from app.services.cos_access import cos_today, is_ceo, iso_utc

router = APIRouter()


class SeenIn(BaseModel):
    objective_ids: List[int] = Field(default_factory=list, max_length=500)
    task_ids: List[int] = Field(default_factory=list, max_length=500)


@router.get("/mine", response_model=APIResponse)
async def my_priorities(db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    today = cos_today()
    ceo = is_ceo(current_user)
    prioritised = list((await db.execute(
        select(DepartmentObjective)
        .options(selectinload(DepartmentObjective.owner))
        .join(TargetDepartment, TargetDepartment.id == DepartmentObjective.department_id)
        .where(DepartmentObjective.is_deleted == False, TargetDepartment.is_deleted == False, DepartmentObjective.priority.in_(list(PRIORITY_RANK)))
    )).scalars().all())

    task_stmt = (
        select(Task)
        .options(selectinload(Task.assigned_to))
        .where(
            Task.is_deleted == False,
            Task.ceo_priority.in_(list(PRIORITY_RANK)),
            Task.status != TaskStatusEnum.completed,
        )
    )
    if not ceo:
        task_stmt = task_stmt.where(or_(Task.assigned_to_id == current_user.id, Task.assigned_to_id == None))
    prioritised_tasks = list((await db.execute(task_stmt)).scalars().all())

    if not prioritised and not prioritised_tasks:
        return success_response(data={"today": today.isoformat(), "items": []}, message="Priorities fetched")

    items = []

    if prioritised:
        if ceo:
            mine = prioritised
        else:
            recipients = await priority_recipients(db, prioritised)
            mine = [o for o in prioritised if current_user.id in recipients.get(o.id, set())]

        if mine:
            depts = {d.id: d for d in (await db.execute(
                select(TargetDepartment).options(selectinload(TargetDepartment.members)).where(TargetDepartment.id.in_({o.department_id for o in mine} or {0}))
            )).scalars().all()}

            # progress, deadline inheritance, and status come from the same roll-up as the department page
            nodes: Dict[int, Dict[str, Any]] = {}
            for did, fy, q in sorted({(o.department_id, o.fiscal_year, o.quarter_number) for o in mine}):
                objs = await objectives_for(db, [did], fy, q)
                tree = build_tree(objs, date.today().isoformat(), tasks=await tasks_for(db, [x.id for x in objs]), dept_codes={did: cos_codes.dept_short_code(depts[did])})

                def walk(ns):
                    for n in ns:
                        nodes[n["id"]] = n
                        walk(n["children"])
                walk(tree)

            seen = {}
            if not ceo:
                seen = {r.objective_id: r for r in (await db.execute(
                    select(PrioritySeen).where(PrioritySeen.user_id == current_user.id, PrioritySeen.objective_id.in_([o.id for o in mine] or [0]))
                )).scalars().all()}

            for o in mine:
                n = nodes.get(o.id)
                if not n or n["status"] == "done":
                    continue
                d = depts[o.department_id]
                s = seen.get(o.id)
                if ceo:
                    popup = False
                elif s is None or s.priority != o.priority:
                    popup = True
                else:
                    popup = o.priority == "P1" and (s.seen_on or "") < today.isoformat()
                items.append({
                    "kind": "objective",
                    "objective_id": o.id,
                    "task_id": None,
                    "full_code": n["full_code"],
                    "title": o.title,
                    "priority": o.priority,
                    "department": {"id": d.id, "name": d.name, "short_code": cos_codes.dept_short_code(d)},
                    "deadline": n.get("deadline") or o.deadline,
                    "progress": n["progress"],
                    "status": n["status"],
                    "owner": user_brief(o.owner),
                    "link": cos_codes.objective_link(d.id, o.id),
                    "set_at": iso_utc(o.priority_set_at),
                    "show_popup": popup,
                })

    if prioritised_tasks:
        t_seen = {}
        if not ceo:
            t_seen = {r.task_id: r for r in (await db.execute(
                select(TaskPrioritySeen).where(TaskPrioritySeen.user_id == current_user.id, TaskPrioritySeen.task_id.in_([t.id for t in prioritised_tasks] or [0]))
            )).scalars().all()}
        for t in prioritised_tasks:
            code_info = await cos_codes.task_code_info(db, t.id)
            s = t_seen.get(t.id)
            if ceo:
                popup = False
            elif s is None or s.priority != t.ceo_priority:
                popup = True
            else:
                popup = t.ceo_priority == "P1" and (s.seen_on or "") < today.isoformat()
            st = t.status.value if hasattr(t.status, "value") else (t.status or "todo")
            dept_info = (code_info or {}).get("department") or {"id": 0, "name": "Task Center", "short_code": "TASK"}
            items.append({
                "kind": "task",
                "objective_id": -t.id,
                "task_id": t.id,
                "full_code": (code_info or {}).get("full_code") or f"TASK-{t.id}",
                "title": t.title,
                "priority": t.ceo_priority,
                "department": dept_info,
                "deadline": (t.deadline or "")[:10] or None,
                "progress": float(t.progress or 0.0),
                "status": st,
                "owner": user_brief(t.assigned_to),
                "link": cos_codes.task_link(t.id),
                "set_at": iso_utc(t.ceo_priority_set_at),
                "show_popup": popup,
            })

    items.sort(key=lambda i: (PRIORITY_RANK[i["priority"]], i["deadline"] is None, i["deadline"] or "", i["objective_id"]))
    return success_response(data={"today": today.isoformat(), "items": items}, message="Priorities fetched")


@router.post("/seen", response_model=APIResponse)
async def mark_seen(body: SeenIn, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    """Remember that I have seen these priorities today (at their current level)."""
    raw_obj_ids = [i for i in dict.fromkeys(body.objective_ids) if i > 0]
    neg_task_ids = [-i for i in dict.fromkeys(body.objective_ids) if i < 0]
    raw_task_ids = list(dict.fromkeys([*body.task_ids, *neg_task_ids]))
    if not raw_obj_ids and not raw_task_ids:
        return success_response(data={"marked": 0}, message="Nothing to mark")

    today = cos_today().isoformat()
    marked = 0

    if raw_obj_ids:
        objs = (await db.execute(select(DepartmentObjective).where(
            DepartmentObjective.id.in_(raw_obj_ids), DepartmentObjective.is_deleted == False, DepartmentObjective.priority.in_(list(PRIORITY_RANK))
        ))).scalars().all()
        existing = {r.objective_id: r for r in (await db.execute(
            select(PrioritySeen).where(PrioritySeen.user_id == current_user.id, PrioritySeen.objective_id.in_([o.id for o in objs] or [0]))
        )).scalars().all()}
        for o in objs:
            row = existing.get(o.id)
            if row:
                row.priority, row.seen_on = o.priority, today
            else:
                db.add(PrioritySeen(user_id=current_user.id, objective_id=o.id, priority=o.priority, seen_on=today))
        marked += len(objs)

    if raw_task_ids:
        tasks = (await db.execute(select(Task).where(
            Task.id.in_(raw_task_ids), Task.is_deleted == False, Task.ceo_priority.in_(list(PRIORITY_RANK))
        ))).scalars().all()
        existing_t = {r.task_id: r for r in (await db.execute(
            select(TaskPrioritySeen).where(TaskPrioritySeen.user_id == current_user.id, TaskPrioritySeen.task_id.in_([t.id for t in tasks] or [0]))
        )).scalars().all()}
        for t in tasks:
            row = existing_t.get(t.id)
            if row:
                row.priority, row.seen_on = t.ceo_priority, today
            else:
                db.add(TaskPrioritySeen(user_id=current_user.id, task_id=t.id, priority=t.ceo_priority, seen_on=today))
        marked += len(tasks)

    try:
        await db.commit()
    except IntegrityError:  # the same person marked it from two tabs at once: the other write already did the job
        await db.rollback()
    return success_response(data={"marked": marked}, message="Marked as seen")
