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
    _iter_open_tasks_tree,
    build_tree,
    objectives_for,
    tasks_for,
    user_brief,
)
from app.core.responses import APIResponse, success_response
from app.models.department_target import (
    DepartmentObjective,
    ObjectiveTask,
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
        depts = {d.id: d for d in (await db.execute(
            select(TargetDepartment).options(selectinload(TargetDepartment.members)).where(TargetDepartment.id.in_({o.department_id for o in prioritised} or {0}))
        )).scalars().all()}

        # Build the full objective trees for every quarter/department that has any prioritised objective.
        # Non-CEO users receive their own OPEN sub-objectives (and unassigned open sub-objectives),
        # never finished sub-objectives and never parent wrappers whose sub-objectives belong to others.
        selected_entries: List[Dict[str, Any]] = []
        selected_ids: set = set()
        obj_by_id: Dict[int, DepartmentObjective] = {o.id: o for o in prioritised}

        for did, fy, q in sorted({(o.department_id, o.fiscal_year, o.quarter_number) for o in prioritised}):
            d = depts.get(did)
            if not d:
                continue
            objs = await objectives_for(db, [did], fy, q)
            for ob in objs:
                obj_by_id[ob.id] = ob
            tree = build_tree(objs, date.today().isoformat(), tasks=await tasks_for(db, [x.id for x in objs]), dept_codes={did: cos_codes.dept_short_code(d)})

            if ceo:
                def walk_ceo(ns, parent_node=None):
                    for n in ns:
                        if n.get("priority") in PRIORITY_RANK and n.get("status") != "done" and n["id"] not in selected_ids:
                            selected_ids.add(n["id"])
                            selected_entries.append({
                                "node": n,
                                "dept": d,
                                "prio": n["priority"],
                                "parent_node": parent_node,
                            })
                        walk_ceo(n.get("children") or [], parent_node=n)
                walk_ceo(tree)
            else:
                def walk_user(ns, inherited_prio=None, parent_node=None):
                    for n in ns:
                        own_prio = n.get("priority") if n.get("priority") in PRIORITY_RANK else None
                        eff_prio = own_prio or inherited_prio
                        kids = n.get("children") or []

                        if kids:
                            # Recurse to sub-objectives first: priority work is scoped per sub-objective.
                            walk_user(kids, inherited_prio=eff_prio, parent_node=n)
                            # Include parent itself ONLY if it has open direct tasks for this user (or unassigned)
                            if eff_prio and n.get("status") != "done":
                                open_direct = _iter_open_tasks_tree(n.get("tasks") or [])
                                if open_direct:
                                    assigned_direct = any((t.get("assignee") or {}).get("id") == current_user.id for t in open_direct)
                                    unassigned_direct = any(not (t.get("assignee") or {}).get("id") for t in open_direct)
                                    if (assigned_direct or unassigned_direct) and n["id"] not in selected_ids:
                                        selected_ids.add(n["id"])
                                        selected_entries.append({
                                            "node": n,
                                            "dept": d,
                                            "prio": eff_prio,
                                            "parent_node": parent_node,
                                        })
                        else:
                            if eff_prio and n.get("status") != "done" and n["id"] not in selected_ids:
                                owner_id = (n.get("owner") or {}).get("id")
                                open_tasks = _iter_open_tasks_tree(n.get("tasks") or [])
                                assigned_to_me = (owner_id == current_user.id) or any(
                                    (t.get("assignee") or {}).get("id") == current_user.id for t in open_tasks
                                )
                                has_unassigned_task = any(not (t.get("assignee") or {}).get("id") for t in open_tasks)
                                is_unassigned = (owner_id is None and (not open_tasks or has_unassigned_task)) or has_unassigned_task
                                if assigned_to_me or is_unassigned:
                                    selected_ids.add(n["id"])
                                    selected_entries.append({
                                        "node": n,
                                        "dept": d,
                                        "prio": eff_prio,
                                        "parent_node": parent_node,
                                    })
                walk_user(tree)

        if selected_entries:
            seen = {}
            if not ceo:
                seen = {r.objective_id: r for r in (await db.execute(
                    select(PrioritySeen).where(
                        PrioritySeen.user_id == current_user.id,
                        PrioritySeen.objective_id.in_([e["node"]["id"] for e in selected_entries] or [0]),
                    )
                )).scalars().all()}

            for entry in selected_entries:
                n = entry["node"]
                d = entry["dept"]
                eff_prio = entry["prio"]
                parent_node = entry["parent_node"]
                oid = n["id"]
                o_model = obj_by_id.get(oid)
                parent_model = obj_by_id.get(parent_node["id"]) if parent_node else None
                set_at_dt = (o_model.priority_set_at if o_model and o_model.priority_set_at else (parent_model.priority_set_at if parent_model else None))

                s = seen.get(oid)
                if ceo:
                    popup = False
                elif s is None or s.priority != eff_prio:
                    popup = True
                else:
                    popup = eff_prio == "P1" and (s.seen_on or "") < today.isoformat()

                items.append({
                    "kind": "objective",
                    "objective_id": oid,
                    "task_id": None,
                    "full_code": n["full_code"],
                    "title": n["title"],
                    "priority": eff_prio,
                    "parent_code": parent_node["full_code"] if parent_node else None,
                    "parent_title": parent_node["title"] if parent_node else None,
                    "department": {"id": d.id, "name": d.name, "short_code": cos_codes.dept_short_code(d)},
                    "deadline": n.get("deadline") or (o_model.deadline if o_model else None),
                    "progress": n["progress"],
                    "status": n["status"],
                    "owner": n.get("owner") or (user_brief(o_model.owner) if o_model else None),
                    "link": cos_codes.objective_link(d.id, oid),
                    "set_at": iso_utc(set_at_dt),
                    "show_popup": popup,
                })

    if prioritised_tasks:
        # Exclude tasks whose linked objective/sub-objective has already been finished ("done")
        done_linked_task_ids = set((await db.execute(
            select(ObjectiveTask.task_id)
            .join(DepartmentObjective, DepartmentObjective.id == ObjectiveTask.objective_id)
            .where(
                ObjectiveTask.task_id.in_([t.id for t in prioritised_tasks] or [0]),
                ObjectiveTask.is_deleted == False,
                DepartmentObjective.is_deleted == False,
                or_(DepartmentObjective.status == "done", DepartmentObjective.progress >= 100.0),
            )
        )).scalars().all())
        prioritised_tasks = [t for t in prioritised_tasks if t.id not in done_linked_task_ids]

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
            DepartmentObjective.id.in_(raw_obj_ids), DepartmentObjective.is_deleted == False
        ))).scalars().all()
        parent_ids = [o.parent_id for o in objs if o.parent_id]
        parents_by_id = {}
        if parent_ids:
            parents_by_id = {
                p.id: p for p in (await db.execute(
                    select(DepartmentObjective).where(DepartmentObjective.id.in_(parent_ids), DepartmentObjective.is_deleted == False)
                )).scalars().all()
            }
        # Support effective priority (own or inherited from prioritized parent objective)
        prio_objs = []
        for o in objs:
            eff_p = o.priority if o.priority in PRIORITY_RANK else (parents_by_id[o.parent_id].priority if o.parent_id in parents_by_id and parents_by_id[o.parent_id].priority in PRIORITY_RANK else None)
            if eff_p:
                prio_objs.append((o, eff_p))
        existing = {r.objective_id: r for r in (await db.execute(
            select(PrioritySeen).where(PrioritySeen.user_id == current_user.id, PrioritySeen.objective_id.in_([o.id for o, _ in prio_objs] or [0]))
        )).scalars().all()}
        for o, eff_p in prio_objs:
            row = existing.get(o.id)
            if row:
                row.priority, row.seen_on = eff_p, today
            else:
                db.add(PrioritySeen(user_id=current_user.id, objective_id=o.id, priority=eff_p, seen_on=today))
        marked += len(prio_objs)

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
