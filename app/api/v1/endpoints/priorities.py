"""CEO priorities on objectives and tasks: who has to be told, and when the pop-up shows again.

GET  /priorities/mine   the open, prioritised objectives and tasks that concern me (the CEO sees all of them, never a pop-up)
POST /priorities/seen   I have read these: stop popping them up (P1 comes back every new day, P2 / P3 only when the priority changes)

The CEO sets a priority with:
  PUT /department-targets/objectives/{id} {"priority": "P1" | "P2" | "P3" | null}
  PUT /workcenter/{task_id}?ceo_priority=P1|P2|P3|""
"""
from datetime import date
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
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
from app.services.cos_timeline import deadline_stats
from app.models.department_target import (
    DepartmentObjective,
    DepartmentObjectiveUpdate,
    ObjectiveTask,
    PinDelegate,
    PriorityPin,
    PrioritySeen,
    TargetDepartment,
    TaskPrioritySeen,
    TimelineEntry,
)
from app.models.task import Task, TaskStatusEnum
from app.models.task_comment import TaskComment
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
    is_delegate = bool((await db.execute(select(PinDelegate.id).where(PinDelegate.user_id == current_user.id))).first())
    see_all = ceo or is_delegate

    ceo_id = current_user.id if ceo else await _find_ceo_id(db)
    ceo_pin_keys = set(r[0] for r in (await db.execute(
        select(PriorityPin.item_key).where(PriorityPin.owner_user_id == ceo_id)
    )).all())
    my_pin_keys = ceo_pin_keys if ceo else set(r[0] for r in (await db.execute(
        select(PriorityPin.item_key).where(PriorityPin.owner_user_id == current_user.id)
    )).all())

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
        )
    )
    if not see_all:
        task_stmt = task_stmt.where(Task.assigned_to_id == current_user.id)
    prioritised_tasks = list((await db.execute(task_stmt)).scalars().all())

    if not prioritised and not prioritised_tasks:
        return success_response(data={"today": today.isoformat(), "items": []}, message="Priorities fetched")

    items = []

    if prioritised:
        depts = {d.id: d for d in (await db.execute(
            select(TargetDepartment).options(selectinload(TargetDepartment.members)).where(TargetDepartment.id.in_({o.department_id for o in prioritised} or {0}))
        )).scalars().all()}

        # Build full objective trees; CEO & pin-delegates see all priority objectives,
        # while regular users only receive objectives/sub-objectives explicitly assigned to them.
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

            if see_all:
                def walk_ceo(ns, parent_node=None):
                    for n in ns:
                        if n.get("priority") in PRIORITY_RANK and n["id"] not in selected_ids:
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
                def _task_tree_has_user(t_list, uid):
                    for tk in t_list or []:
                        if (tk.get("assignee") or {}).get("id") == uid:
                            return True
                        if _task_tree_has_user(tk.get("subtasks"), uid):
                            return True
                    return False

                def _node_concerns_user(node, uid):
                    if (node.get("owner") or {}).get("id") == uid:
                        return True
                    if _task_tree_has_user(node.get("tasks"), uid):
                        return True
                    return any(_node_concerns_user(ch, uid) for ch in (node.get("children") or []))

                def _highest_tree_prio(node, inherited=None):
                    best = node.get("priority") if node.get("priority") in PRIORITY_RANK else inherited
                    for ch in (node.get("children") or []):
                        sub_p = _highest_tree_prio(ch, best)
                        if sub_p and (not best or PRIORITY_RANK[sub_p] < PRIORITY_RANK[best]):
                            best = sub_p
                    return best

                def walk_user(ns, inherited_prio=None, parent_node=None):
                    for n in ns:
                        own_prio = n.get("priority") if n.get("priority") in PRIORITY_RANK else None
                        eff_prio = own_prio or inherited_prio
                        kids = n.get("children") or []
                        owner_id = (n.get("owner") or {}).get("id")

                        if parent_node is None and not eff_prio:
                            eff_prio = _highest_tree_prio(n)

                        concerns_me = _node_concerns_user(n, current_user.id)
                        if kids:
                            walk_user(kids, inherited_prio=eff_prio, parent_node=n)
                            if eff_prio and (owner_id == current_user.id or (parent_node is None and concerns_me)) and n["id"] not in selected_ids:
                                selected_ids.add(n["id"])
                                selected_entries.append({
                                    "node": n,
                                    "dept": d,
                                    "prio": eff_prio,
                                    "parent_node": parent_node,
                                })
                        else:
                            if eff_prio and (owner_id == current_user.id or concerns_me) and n["id"] not in selected_ids:
                                selected_ids.add(n["id"])
                                selected_entries.append({
                                    "node": n,
                                    "dept": d,
                                    "prio": eff_prio,
                                    "parent_node": parent_node,
                                })
                walk_user(tree)

        if selected_entries:
            entry_obj_ids = [e["node"]["id"] for e in selected_entries]
            seen = {}
            if not ceo:
                seen = {r.objective_id: r for r in (await db.execute(
                    select(PrioritySeen).where(
                        PrioritySeen.user_id == current_user.id,
                        PrioritySeen.objective_id.in_(entry_obj_ids or [0]),
                    )
                )).scalars().all()}

            obj_followup_max: Dict[int, Any] = {}
            if entry_obj_ids:
                for oid_val, max_dt in (await db.execute(
                    select(DepartmentObjectiveUpdate.objective_id, func.max(DepartmentObjectiveUpdate.created_at))
                    .where(DepartmentObjectiveUpdate.objective_id.in_(entry_obj_ids), DepartmentObjectiveUpdate.is_deleted == False)
                    .group_by(DepartmentObjectiveUpdate.objective_id)
                )).all():
                    if max_dt:
                        obj_followup_max[oid_val] = max_dt
                for oid_val, max_dt in (await db.execute(
                    select(TimelineEntry.entity_id, func.max(TimelineEntry.created_at))
                    .where(
                        TimelineEntry.entity == "objective",
                        TimelineEntry.entity_id.in_(entry_obj_ids),
                        TimelineEntry.kind == "update",
                        TimelineEntry.is_deleted == False,
                    )
                    .group_by(TimelineEntry.entity_id)
                )).all():
                    if max_dt and (oid_val not in obj_followup_max or max_dt > obj_followup_max[oid_val]):
                        obj_followup_max[oid_val] = max_dt

            obj_dl_stats = await deadline_stats(db, "objective", entry_obj_ids)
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
                owner_id = (n.get("owner") or {}).get("id")
                is_mine = (owner_id == current_user.id)
                if ceo or n.get("status") == "done" or (is_delegate and not is_mine):
                    popup = False
                elif s is None or s.priority != eff_prio:
                    popup = True
                else:
                    popup = eff_prio == "P1" and (s.seen_on or "") < today.isoformat()

                pin_key = f"obj-{oid}"
                items.append({
                    "kind": "objective",
                    "objective_id": oid,
                    "task_id": None,
                    "full_code": n["full_code"],
                    "title": n["title"],
                    "priority": eff_prio,
                    "parent_id": parent_node["id"] if parent_node else None,
                    "parent_code": parent_node["full_code"] if parent_node else None,
                    "parent_title": parent_node["title"] if parent_node else None,
                    "department": {"id": d.id, "name": d.name, "short_code": cos_codes.dept_short_code(d)},
                    "deadline": n.get("deadline") or (o_model.deadline if o_model else None),
                    "original_deadline": (obj_dl_stats.get(oid) or {}).get("original") or n.get("original_deadline"),
                    "created_at": iso_utc(o_model.created_at) if o_model else None,
                    "updated_at": iso_utc(o_model.updated_at) if o_model else None,
                    "last_followup_at": iso_utc(obj_followup_max.get(oid)),
                    "is_pinned": (pin_key in ceo_pin_keys) or (pin_key in my_pin_keys),
                    "is_ceo_pinned": pin_key in ceo_pin_keys,
                    "ceo_warned": bool(getattr(o_model, "ceo_warned", False)) if o_model else False,
                    "progress": n["progress"],
                    "status": n["status"],
                    "owner": n.get("owner") or (user_brief(o_model.owner) if o_model else None),
                    "link": cos_codes.objective_link(d.id, oid),
                    "set_at": iso_utc(set_at_dt),
                    "show_popup": popup,
                })

    if prioritised_tasks and not see_all:
        # Exclude open tasks whose linked objective/sub-objective is already "done",
        # but keep completed tasks so teammates still see finished priorities inline.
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
        prioritised_tasks = [
            t for t in prioritised_tasks
            if t.id not in done_linked_task_ids
            or (t.status.value if hasattr(t.status, "value") else (t.status or "")) in ("completed", "done")
        ]

    if prioritised_tasks:
        pt_ids = [t.id for t in prioritised_tasks]
        t_seen = {}
        if not ceo:
            t_seen = {r.task_id: r for r in (await db.execute(
                select(TaskPrioritySeen).where(TaskPrioritySeen.user_id == current_user.id, TaskPrioritySeen.task_id.in_(pt_ids or [0]))
            )).scalars().all()}

        task_followup_max: Dict[int, Any] = {}
        if pt_ids:
            for tid_val, max_dt in (await db.execute(
                select(TaskComment.task_id, func.max(TaskComment.created_at))
                .where(TaskComment.task_id.in_(pt_ids), TaskComment.is_deleted == False)
                .group_by(TaskComment.task_id)
            )).all():
                if max_dt:
                    task_followup_max[tid_val] = max_dt
            for tid_val, max_dt in (await db.execute(
                select(TimelineEntry.entity_id, func.max(TimelineEntry.created_at))
                .where(
                    TimelineEntry.entity == "task",
                    TimelineEntry.entity_id.in_(pt_ids),
                    TimelineEntry.kind == "update",
                    TimelineEntry.is_deleted == False,
                )
                .group_by(TimelineEntry.entity_id)
            )).all():
                if max_dt and (tid_val not in task_followup_max or max_dt > task_followup_max[tid_val]):
                    task_followup_max[tid_val] = max_dt

        for t in prioritised_tasks:
            code_info = await cos_codes.task_code_info(db, t.id)
            s = t_seen.get(t.id)
            is_mine_t = (t.assigned_to_id == current_user.id)
            st = t.status.value if hasattr(t.status, "value") else (t.status or "todo")
            is_done_t = st in ("completed", "done")
            if ceo or is_done_t or (is_delegate and not is_mine_t):
                popup = False
            elif s is None or s.priority != t.ceo_priority:
                popup = True
            else:
                popup = t.ceo_priority == "P1" and (s.seen_on or "") < today.isoformat()
            dept_obj = (code_info or {}).get("department")
            dept_info = (
                {"id": dept_obj.id, "name": dept_obj.name, "short_code": cos_codes.dept_short_code(dept_obj)}
                if dept_obj is not None and not isinstance(dept_obj, dict)
                else (dept_obj or {"id": 0, "name": "Task Center", "short_code": "TASK"})
            )
            pin_key = f"task-{t.id}"
            items.append({
                "kind": "task",
                "objective_id": -t.id,
                "task_id": t.id,
                "full_code": (code_info or {}).get("full_code") or f"TASK-{t.id}",
                "title": t.title,
                "priority": t.ceo_priority,
                "department": dept_info,
                "deadline": (t.deadline or "")[:10] or None,
                "original_deadline": (t.original_deadline or "")[:10] or None,
                "actual_completion_date": t.actual_completion_date,
                "start_date": (t.start_date or "")[:10] or None,
                "extended_time": t.extended_time,
                "scheduled_date": t.scheduled_date,
                "scheduled_start_time": t.scheduled_start_time,
                "scheduled_end_time": t.scheduled_end_time,
                "is_pinned": bool(getattr(t, "is_pinned", False)) or (pin_key in ceo_pin_keys) or (pin_key in my_pin_keys),
                "is_ceo_pinned": pin_key in ceo_pin_keys,
                "created_at": iso_utc(t.created_at),
                "updated_at": iso_utc(t.updated_at),
                "last_followup_at": iso_utc(task_followup_max.get(t.id)),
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


class PinIn(BaseModel):
    item_key: str = Field(..., min_length=1, max_length=64)
    pinned: bool = True
    for_ceo: bool = False


class PinDelegateIn(BaseModel):
    user_id: int
    allowed: bool = True


async def _find_ceo_id(db: AsyncSession) -> int:
    row = (await db.execute(
        select(User.id).where(User.is_deleted == False, or_(User.role.ilike("ceo"), User.id == 1)).order_by(User.id)
    )).first()
    return int(row[0]) if row else 1


@router.get("/pins", response_model=APIResponse)
async def get_pins(db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    ceo = is_ceo(current_user)
    ceo_id = current_user.id if ceo else await _find_ceo_id(db)
    is_delegate = bool((await db.execute(select(PinDelegate.id).where(PinDelegate.user_id == current_user.id))).first())

    my_pins = [r[0] for r in (await db.execute(
        select(PriorityPin.item_key).where(PriorityPin.owner_user_id == current_user.id).order_by(PriorityPin.id.desc())
    )).all()]

    ceo_pins: List[str] = []
    if ceo:
        ceo_pins = my_pins
    elif is_delegate:
        ceo_pins = [r[0] for r in (await db.execute(
            select(PriorityPin.item_key).where(PriorityPin.owner_user_id == ceo_id).order_by(PriorityPin.id.desc())
        )).all()]

    delegates: List[int] = []
    if ceo:
        delegates = [int(r[0]) for r in (await db.execute(select(PinDelegate.user_id))).all()]

    return success_response(data={
        "my_pins": my_pins,
        "ceo_pins": ceo_pins,
        "can_pin_for_ceo": ceo or is_delegate,
        "delegates": delegates,
    }, message="Pins fetched")


@router.post("/pins", response_model=APIResponse)
async def toggle_pin(body: PinIn, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    ceo = is_ceo(current_user)
    if body.for_ceo and not ceo:
        is_delegate = bool((await db.execute(select(PinDelegate.id).where(PinDelegate.user_id == current_user.id))).first())
        if not is_delegate:
            raise HTTPException(status_code=403, detail="Only the CEO or delegated users can pin for the CEO.")

    target_owner_id = (current_user.id if ceo else await _find_ceo_id(db)) if body.for_ceo else current_user.id

    if body.pinned:
        existing = (await db.execute(
            select(PriorityPin).where(PriorityPin.owner_user_id == target_owner_id, PriorityPin.item_key == body.item_key)
        )).scalars().first()
        if not existing:
            db.add(PriorityPin(owner_user_id=target_owner_id, item_key=body.item_key, pinned_by_id=current_user.id))
            await db.commit()
    else:
        await db.execute(
            delete(PriorityPin).where(PriorityPin.owner_user_id == target_owner_id, PriorityPin.item_key == body.item_key)
        )
        await db.commit()
    return success_response(data={"item_key": body.item_key, "pinned": body.pinned, "for_ceo": body.for_ceo}, message="Pin updated")


@router.post("/pin-delegates", response_model=APIResponse)
async def set_pin_delegate(body: PinDelegateIn, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    if not is_ceo(current_user):
        raise HTTPException(status_code=403, detail="Only the CEO can manage pinning access.")
    if body.allowed:
        existing = (await db.execute(select(PinDelegate).where(PinDelegate.user_id == body.user_id))).scalars().first()
        if not existing:
            db.add(PinDelegate(user_id=body.user_id, granted_by_id=current_user.id))
            await db.commit()
    else:
        await db.execute(delete(PinDelegate).where(PinDelegate.user_id == body.user_id))
        await db.commit()
    return success_response(data={"user_id": body.user_id, "allowed": body.allowed}, message="Pinning access updated")
