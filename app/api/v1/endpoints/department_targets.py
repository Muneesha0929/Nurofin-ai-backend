"""Department targets: the Director writes one message per department per quarter,
the HOD turns it into objectives and sub-objectives.

Who can do what:
- Director (ceo / super_admin): create and edit departments, write company headline and
  department messages, mark the quarter result.
- HOD of a department: read the message, add / edit / delete that department's objectives.
- Owner of an objective: update its status and progress.
- Director, HOD, owner and department members: post updates on an objective.
- HOD and members: read their own departments. Other departments are not visible to them.
- Everyone signed in: the company line, the overall progress, company and monthly targets.
"""
from datetime import date, datetime, timedelta
import json
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import String, cast, func, inspect as sa_inspect, or_, text as sa_text
from sqlalchemy.orm import aliased, selectinload

from app.api import deps
from app.core.responses import APIResponse, success_response
from app.core.live_events import publish_live_event
from app.models.department_target import (
    CompanyQuarterGoal,
    CompanyWidget,
    DepartmentObjective,
    MonthlyTarget,
    ObjectiveTask,
    DepartmentObjectiveUpdate,
    DepartmentQuarterTarget,
    TargetDepartment,
    TimelineEntry,
)
from app.models.notification import Notification, NotificationTypeEnum
from app.models.project import Project
from app.models.task import Task
from app.models.task_comment import TaskComment
from app.models.quarter import Quarter, QuarterStatusEnum
from sqlalchemy import update as sa_update
from app.models.user import User
from app.schemas.department_target import (
    CompanyGoalUpdate,
    DepartmentCreate,
    DepartmentUpdate,
    ObjectiveCreate,
    ObjectiveUpdate,
    MonthlyTargetCreate,
    MonthlyTargetUpdate,
    ObjectiveUpdatePost,
    TaskLink,
    WidgetCreate,
    WidgetOrder,
    WidgetUpdate,
    QuarterTargetUpdate,
    DeadlineChange,
)
from app.services import cos_codes
from app.services.cos_access import (  # noqa: F401  (re-exported: other modules import these from here)
    DIRECTOR_ROLES,
    cos_today,
    is_ceo,
    is_director,
    iso_utc,
    task_access,
    user_role as _role,
)
from app.services.cos_codes import dept_short_code, normalize_short_code  # noqa: F401
from app.services.cos_timeline import add_entry, clean_date, clean_reason, deadline_stats
from app.services.mentions import extract_mentioned_users

router = APIRouter()

OUTCOMES = {"achieved": "Achieved", "met_partly": "Met partly", "not_met": "Not met"}
QUARTER_MONTHS = {1: ("Apr", "Jun"), 2: ("Jul", "Sep"), 3: ("Oct", "Dec"), 4: ("Jan", "Mar")}


# ----------------------------------------------------------------- helpers

def require_director(user: User) -> None:
    if not is_director(user):
        raise HTTPException(status_code=403, detail="Only the Director can do this.")


def current_quarter(today: Optional[date] = None) -> tuple[int, int]:
    today = today or date.today()
    if today.month >= 4:
        return today.year, (today.month - 4) // 3 + 1
    return today.year - 1, 4


def quarter_info(fy: int, q: int) -> Dict[str, Any]:
    start_year = fy if q < 4 else fy + 1
    start_month = {1: 4, 2: 7, 3: 10, 4: 1}[q]
    end_month = start_month + 2
    end_day = 30 if end_month in (6, 9) else 31
    first, last = QUARTER_MONTHS[q]
    cur = current_quarter()
    status = "current" if (fy, q) == cur else ("past" if (fy, q) < cur else "upcoming")
    return {
        "fiscal_year": fy,
        "quarter_number": q,
        "label": f"Q{q} FY {fy}-{str(fy + 1)[-2:]}",
        "short": f"Q{q}",
        "range": f"{first} – {last} {start_year}",
        "start": f"{start_year}-{start_month:02d}-01",
        "end": f"{start_year}-{end_month:02d}-{end_day}",
        "status": status,
    }


def check_quarter(fy: int, q: int) -> None:
    if q not in (1, 2, 3, 4) or not (2000 <= fy <= 2100):
        raise HTTPException(status_code=400, detail="Unknown quarter.")


def user_brief(u: Optional[User]) -> Optional[Dict[str, Any]]:
    if not u:
        return None
    return {"id": u.id, "name": u.full_name or u.email, "avatar": u.profile_picture}


async def get_department(db: AsyncSession, dept_id: int) -> TargetDepartment:
    res = await db.execute(
        select(TargetDepartment)
        .options(selectinload(TargetDepartment.hod), selectinload(TargetDepartment.members))
        .filter(TargetDepartment.id == dept_id, TargetDepartment.is_deleted == False)
    )
    dept = res.scalars().first()
    if not dept:
        raise HTTPException(status_code=404, detail="Department not found.")
    return dept


async def check_short_code_free(db: AsyncSession, code: Optional[str], except_id: Optional[int] = None) -> None:
    """400 "##PROD is already used by Product" when another department already shows this prefix
    (a typed short code, or the one it gets from its name)."""
    if not code:
        return
    others = (await db.execute(select(TargetDepartment).filter(TargetDepartment.is_deleted == False))).scalars().all()
    for d in others:
        if d.id != except_id and dept_short_code(d) == code:
            raise HTTPException(status_code=400, detail=f"##{code} is already used by {d.name}. Pick a different short code.")


async def load_users(db: AsyncSession, ids: List[int]) -> List[User]:
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return []
    res = await db.execute(select(User).filter(User.id.in_(ids), User.is_deleted == False))
    users = res.scalars().all()
    if len(users) != len(ids):
        raise HTTPException(status_code=400, detail="One or more people were not found.")
    return list(users)


def can_see(user: User, dept: TargetDepartment) -> bool:
    """Show the department only to members who are in that department, or HOD, or Director/CEO."""
    if is_director(user):
        return True
    if dept.hod_id is not None and dept.hod_id == user.id:
        return True
    return any(m.id == user.id for m in dept.members)


def require_see(user: User, dept: TargetDepartment) -> None:
    if not can_see(user, dept):
        raise HTTPException(status_code=403, detail="You are not part of this department.")


def can_plan(user: User, dept: TargetDepartment) -> bool:
    """Only the Director/CEO and the department HOD can set targets and objectives."""
    if is_director(user):
        return True
    return dept.hod_id is not None and dept.hod_id == user.id


def leaf_progress(o: DepartmentObjective) -> float:
    return 100.0 if o.status == "done" else float(o.progress or 0)


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    now_utc = datetime.utcnow()
    if dt > now_utc + timedelta(minutes=15):
        dt = dt - timedelta(hours=5, minutes=30)
    s = dt.isoformat()
    if not s.endswith("Z") and "+" not in s:
        s += "Z"
    return s


def build_tree(objs: List[DepartmentObjective], today: str, root_ids: Optional[List[int]] = None,
               tasks: Optional[Dict[int, List[Dict[str, Any]]]] = None,
               dept_codes: Optional[Dict[int, str]] = None,
               updates: Optional[Dict[int, List[Dict[str, Any]]]] = None,
               can_plan_dept: Optional[bool] = None,
               user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Objectives with their sub-objectives and linked Task Center tasks.
    Progress rolls up from children/tasks unless the owner/assignee set a manual percentage.
    Codes come from the stored numbers (cos_codes), `full_code` adds the department prefix when dept_codes is given."""
    tasks = tasks or {}
    dept_codes = dept_codes or {}
    updates = updates or {}
    obj_by_id: Dict[int, DepartmentObjective] = {o.id: o for o in objs}
    children: Dict[Optional[int], List[DepartmentObjective]] = {}
    for o in objs:
        children.setdefault(o.parent_id, []).append(o)
    for lst in children.values():
        lst.sort(key=lambda x: (x.seq or 0, x.id))

    def node(o: DepartmentObjective, parent_obj: Optional[DepartmentObjective] = None) -> Dict[str, Any]:
        code = cos_codes.objective_code(o, obj_by_id)
        dcode = dept_codes.get(o.department_id)
        child_objs = children.get(o.id, [])
        kids = [node(k, parent_obj=o) for k in child_objs]
        linked = cos_codes.assign_task_codes(tasks.get(o.id, []), code, dcode)
        parts = [k["progress"] for k in kids] + [100.0 if t["done"] else float(t.get("progress") or 0.0) for t in linked]
        explicit_done = (o.status == "done" and bool(getattr(o, "progress_manual", False)))
        is_manual = explicit_done or (bool(getattr(o, "progress_manual", False)) and not kids)
        if explicit_done:
            progress = 100.0
        elif is_manual:
            progress = leaf_progress(o)
        elif parts:
            progress = round(sum(parts) / len(parts), 1)
        else:
            progress = leaf_progress(o)
        rolled = bool(parts) and not is_manual
        done = progress >= 100
        eff_parent = parent_obj or (obj_by_id.get(o.parent_id) if o.parent_id else None)
        proj = getattr(o, "project", None) or (getattr(eff_parent, "project", None) if eff_parent else None)
        eff_project_id = o.project_id if o.project_id is not None else (eff_parent.project_id if eff_parent else None)
        eff_deadline = o.deadline or (eff_parent.deadline if eff_parent else None)
        is_task_assignee = user_id is not None and any((t.get("assignee") or {}).get("id") == user_id for t in linked)
        can_update_pct = (
            user_id is not None
            and not kids
            and (
                bool(can_plan_dept)
                or o.owner_id == user_id
                or (eff_parent is not None and eff_parent.owner_id == user_id)
                or is_task_assignee
            )
        )
        upd_list = updates.get(o.id, [])
        last_followup_at = max((u["created_at"] for u in upd_list if u.get("created_at")), default=None)
        return {
            "id": o.id,
            "parent_id": o.parent_id,
            "code": code,
            "full_code": cos_codes.full(dcode, code),
            "title": o.title,
            "description": o.description,
            "owner": user_brief(o.owner),
            "project_id": eff_project_id,
            "own_project_id": o.project_id,
            "project_name": proj.name if proj else None,
            "project": {"id": proj.id, "name": proj.name} if proj else None,
            "deadline": eff_deadline,
            "own_deadline": o.deadline,
            "original_deadline": getattr(o, "_original_deadline", None) or eff_deadline,
            "deadline_changes": getattr(o, "_deadline_changes", 0),
            "priority": o.priority,
            "priority_set_at": iso_utc(o.priority_set_at),
            "ceo_warned": bool(getattr(o, "ceo_warned", False)),
            "created_at": _iso_utc(o.created_at),
            "updated_at": _iso_utc(o.updated_at),
            "last_followup_at": last_followup_at,
            # a parent's status follows its children; a leaf keeps what its owner set
            "status": "done" if done else ("in_progress" if rolled and progress > 0 else ("not_started" if rolled else (o.status or "not_started"))),
            "progress": progress,
            "progress_manual": bool(getattr(o, "progress_manual", False)),
            "progress_from": "manual" if is_manual or not parts else ("tasks" if linked and not kids else "children"),
            "can_update_progress": can_update_pct,
            "overdue": bool(eff_deadline and eff_deadline < today and not done),
            "tasks": linked,
            "updates": upd_list,
            "update_count": len(upd_list),
            "children": kids,
        }

    if root_ids is not None:
        roots = [node(o, parent_obj=obj_by_id.get(o.parent_id) if o.parent_id else None) for o in objs if o.id in root_ids]
    else:
        roots = [node(o) for o in children.get(None, [])]
    for r in roots:
        r["health"] = health(r)
    return roots


def health(n: Dict[str, Any]) -> str:
    """Like the design: done; off track if an overdue item is under 50%; at risk if anything is overdue; else on track."""
    if n["progress"] >= 100:
        return "done"
    late: List[Dict[str, Any]] = []

    def walk(x):
        if not x["children"] and x["overdue"]:
            late.append(x)
        for c in x["children"]:
            walk(c)

    walk(n)
    if any(x["progress"] < 50 for x in late):
        return "off"
    return "risk" if late else "on"


def summarize(tree: List[Dict[str, Any]]) -> Dict[str, Any]:
    flat: List[Dict[str, Any]] = []

    def walk(nodes):
        for n in nodes:
            flat.append(n)
            walk(n["children"])

    walk(tree)
    return {
        "progress": round(sum(n["progress"] for n in tree) / len(tree), 1) if tree else None,
        "objectives": len(tree),
        "items": len(flat),
        "done": sum(1 for n in flat if n["status"] == "done"),
        "overdue": sum(1 for n in flat if n["overdue"] and not n["children"]),
        "health": {k: sum(1 for n in tree if n["health"] == k) for k in ("on", "risk", "off", "done")},
    }


def target_payload(t: Optional[DepartmentQuarterTarget]) -> Dict[str, Any]:
    return {
        "message": t.message if t else None,
        "message_updated_at": t.message_updated_at.isoformat() if t and t.message_updated_at else None,
        "outcome": t.outcome if t else None,
        "outcome_label": OUTCOMES.get(t.outcome) if t and t.outcome else None,
        "outcome_note": t.outcome_note if t else None,
    }


def is_unread_for_hod(t: Optional[DepartmentQuarterTarget]) -> bool:
    return bool(t and t.message and t.message_updated_at and (t.hod_seen_at is None or t.hod_seen_at < t.message_updated_at))


def dept_payload(d: TargetDepartment) -> Dict[str, Any]:
    return {
        "id": d.id,
        "name": d.name,
        "short_code": dept_short_code(d),
        "hod": user_brief(d.hod),
        "members": [user_brief(m) for m in d.members if not m.is_deleted],
    }


async def objectives_for(db: AsyncSession, dept_ids: List[int], fy: int, q: Optional[int] = None) -> List[DepartmentObjective]:
    if not dept_ids:
        return []
    stmt = (
        select(DepartmentObjective)
        .options(selectinload(DepartmentObjective.owner), selectinload(DepartmentObjective.project))
        .filter(
            DepartmentObjective.department_id.in_(dept_ids),
            DepartmentObjective.fiscal_year == fy,
            DepartmentObjective.is_deleted == False,
        )
    )
    if q is not None:
        stmt = stmt.filter(DepartmentObjective.quarter_number == q)
    objs = list((await db.execute(stmt)).scalars().all())
    stats = await deadline_stats(db, "objective", [o.id for o in objs])
    for o in objs:  # read by build_tree: first deadline and how often it moved
        st = stats.get(o.id)
        o._original_deadline = (st["original"] if st else None) or o.deadline
        o._deadline_changes = st["changes"] if st else 0
    return objs


def _status(v) -> str:
    return str(v.value if hasattr(v, "value") else (v or "todo"))


def _filter_unassigned_tree(tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep only objectives/sub-objectives with no assigned owner (so everyone can see unassigned work)."""
    out: List[Dict[str, Any]] = []
    for n in tree:
        if n.get("owner") is None:
            out.append(n)
        else:
            unassigned_kids = [c for c in (n.get("children") or []) if c.get("owner") is None]
            if unassigned_kids:
                out.append({**n, "children": unassigned_kids})
    return out


def _has_unassigned_in_dept(objs: List[DepartmentObjective]) -> bool:
    return any(o.owner_id is None for o in objs)


async def updates_for(db: AsyncSession, objective_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
    """Batch-load updates / follow-ups posted on objectives and sub-objectives."""
    if not objective_ids:
        return {}
    rows = (await db.execute(
        select(DepartmentObjectiveUpdate)
        .options(selectinload(DepartmentObjectiveUpdate.user))
        .filter(
            DepartmentObjectiveUpdate.objective_id.in_(objective_ids),
            DepartmentObjectiveUpdate.is_deleted == False,
        )
        .order_by(DepartmentObjectiveUpdate.created_at.desc(), DepartmentObjectiveUpdate.id.desc())
    )).scalars().all()
    out: Dict[int, List[Dict[str, Any]]] = {}
    for u in rows:
        out.setdefault(u.objective_id, []).append({
            "id": u.id,
            "objective_id": u.objective_id,
            "user": user_brief(u.user),
            "text": u.text,
            "created_at": _iso_utc(u.created_at),
        })
    return out


async def tasks_for(db: AsyncSession, objective_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
    """Task Center tasks linked to these objectives, keyed by objective id.
    Includes task descriptions, follow-up comments, and nested subtasks."""
    if not objective_ids:
        return {}
    link_rows = (await db.execute(
        select(ObjectiveTask.objective_id, Task, ObjectiveTask.seq)
        .join(Task, Task.id == ObjectiveTask.task_id)
        .filter(ObjectiveTask.objective_id.in_(objective_ids), ObjectiveTask.is_deleted == False, Task.is_deleted == False)
        .order_by(ObjectiveTask.seq, Task.id)
    )).all()
    if not link_rows:
        return {}
    rows = [(oid, t) for oid, t, _ in link_rows]
    link_seq: Dict[int, int] = {t.id: seq for _, t, seq in link_rows}

    root_tasks = [t for _, t in rows]
    all_tasks_by_id: Dict[int, Task] = {t.id: t for t in root_tasks}
    children_by_parent: Dict[int, List[Task]] = {}

    # Iteratively load subtasks up to 5 levels deep
    frontier = [t.id for t in root_tasks]
    for _ in range(5):
        if not frontier:
            break
        sub_rows = (await db.execute(
            select(Task)
            .filter(Task.parent_id.in_(frontier), Task.is_deleted == False)
            .order_by(Task.id)
        )).scalars().all()
        next_frontier = []
        for st in sub_rows:
            children_by_parent.setdefault(st.parent_id, []).append(st)
            if st.id not in all_tasks_by_id:
                all_tasks_by_id[st.id] = st
                next_frontier.append(st.id)
        frontier = next_frontier

    all_tids = list(all_tasks_by_id.keys())

    # Batch-load comments / follow-ups for all linked tasks and subtasks
    comment_rows = (await db.execute(
        select(TaskComment)
        .filter(TaskComment.task_id.in_(all_tids), TaskComment.is_deleted == False)
        .order_by(TaskComment.created_at.asc(), TaskComment.id.asc())
    )).scalars().all()

    # Collect all user IDs and project IDs needed
    uids = set()
    pids = set()
    for t in all_tasks_by_id.values():
        if t.assigned_to_id:
            uids.add(t.assigned_to_id)
        if t.assigned_by_id:
            uids.add(t.assigned_by_id)
        if t.project_id:
            pids.add(t.project_id)
    for c in comment_rows:
        if c.user_id:
            uids.add(c.user_id)

    people: Dict[int, User] = {}
    if uids:
        people = {u.id: u for u in (await db.execute(select(User).filter(User.id.in_(uids)))).scalars().all()}

    task_stats = await deadline_stats(db, "task", all_tids)

    projects_map: Dict[int, str] = {}
    if pids:
        projects_map = {p.id: p.name for p in (await db.execute(select(Project).filter(Project.id.in_(pids)))).scalars().all()}

    # Group comments per task with nested replies
    comments_by_task: Dict[int, List[Dict[str, Any]]] = {}
    comments_map: Dict[int, Dict[str, Any]] = {}
    for c in comment_rows:
        attachments_data = []
        is_followup = False
        completed_by_name = None
        completed_at = None
        if c.attachments:
            try:
                parsed = json.loads(c.attachments)
                if isinstance(parsed, dict):
                    attachments_data = parsed.get("files", [])
                    is_followup = bool(parsed.get("is_followup_completed", False))
                    completed_by_name = parsed.get("completed_by_name")
                    completed_at = parsed.get("completed_at")
                elif isinstance(parsed, list):
                    attachments_data = parsed
            except Exception:
                attachments_data = [{"name": "Attachment", "url": c.attachments}]

        u = people.get(c.user_id)
        c_dict = {
            "id": c.id,
            "task_id": c.task_id,
            "user_id": c.user_id,
            "user_name": (u.full_name or u.email) if u else "Unknown User",
            "user_avatar": u.profile_picture if u else None,
            "content": c.content,
            "parent_id": c.parent_id,
            "attachments": attachments_data,
            "is_followup_completed": is_followup,
            "completed_by_name": completed_by_name,
            "completed_at": completed_at,
            "created_at": _iso_utc(c.created_at),
            "replies": [],
        }
        comments_map[c.id] = c_dict

    for cid, c_dict in comments_map.items():
        pid = c_dict["parent_id"]
        if pid and pid in comments_map:
            comments_map[pid]["replies"].append(c_dict)
        else:
            comments_by_task.setdefault(c_dict["task_id"], []).append(c_dict)

    today = date.today().isoformat()

    child_seqs = await cos_codes.stored_child_seqs(db, [i for i, t in all_tasks_by_id.items() if t.parent_id])

    def serialize_task_node(t: Task, visited: set) -> Optional[Dict[str, Any]]:
        if t.id in visited:
            return None
        visited.add(t.id)
        st = _status(t.status)
        done = st in ("completed", "done")
        dl = (t.deadline or "")[:10] or None
        followups = comments_by_task.get(t.id, [])
        pending_followups = sum(1 for f in followups if not f.get("is_followup_completed"))
        followup_dates = [f.get("created_at") for f in followups if f.get("created_at")]
        for f in followups:
            for rep in (f.get("replies") or []):
                if rep.get("created_at"):
                    followup_dates.append(rep.get("created_at"))
        last_followup_at = max(followup_dates) if followup_dates else None
        sub_nodes = []
        for child in children_by_parent.get(t.id, []):
            node_c = serialize_task_node(child, visited)
            if node_c is not None:
                sub_nodes.append(node_c)
        return {
            "id": t.id,
            "parent_id": t.parent_id,
            "child_seq": child_seqs.get(t.id),
            "title": t.title,
            "description": t.description,
            "status": st,
            "priority": _status(t.priority) if t.priority else "medium",
            "ceo_priority": getattr(t, "ceo_priority", None),
            "done": done,
            "start_date": (t.start_date or "")[:10] or None,
            "deadline": dl,
            "original_deadline": (t.original_deadline or "")[:10] or (task_stats.get(t.id) or {}).get("original") or dl,
            "deadline_changes": (task_stats.get(t.id) or {}).get("changes", 0),
            "seq": link_seq.get(t.id),
            "scheduled_date": (t.scheduled_date or "")[:10] or dl,
            "scheduled_start_time": t.scheduled_start_time,
            "scheduled_end_time": t.scheduled_end_time,
            "actual_completion_date": getattr(t, "actual_completion_date", None),
            "extended_time": getattr(t, "extended_time", None),
            "verification_status": getattr(t, "verification_status", None),
            "verification_note": getattr(t, "verification_note", None),
            "is_pinned": bool(getattr(t, "is_pinned", False)),
            "ceo_warned": bool(getattr(t, "ceo_warned", False)),
            "created_at": _iso_utc(t.created_at),
            "updated_at": _iso_utc(t.updated_at),
            "last_followup_at": last_followup_at,
            "progress": float(t.progress or 0.0),
            "overdue": bool(dl and dl < today and not done),
            "project_id": t.project_id,
            "project_name": projects_map.get(t.project_id) if t.project_id else None,
            "quarter_id": t.quarter_id,
            "assignee": user_brief(people.get(t.assigned_to_id)),
            "assigned_by": user_brief(people.get(t.assigned_by_id)),
            "followups": followups,
            "followup_count": len(followups),
            "pending_followup_count": pending_followups,
            "subtasks": sub_nodes,
        }

    oid_task_ids: Dict[int, set] = {}
    for oid, t in rows:
        oid_task_ids.setdefault(oid, set()).add(t.id)

    out: Dict[int, List[Dict[str, Any]]] = {}
    for oid, t in rows:
        # If this task's parent is also linked to the same objective, it renders nested under that parent
        if t.parent_id and t.parent_id in oid_task_ids.get(oid, set()):
            continue
        serialized = serialize_task_node(t, set())
        if serialized is not None:
            out.setdefault(oid, []).append(serialized)
    return out


async def task_quarter_id(db: AsyncSession, fy: int, q: int, create: bool = False) -> Optional[int]:
    """The Task Center keeps its own quarter rows (the Q1 / Q2 tabs). Find the one for this fiscal
    quarter: first by date range (how the Task Center itself files tasks), then by year + number.
    With create=True a missing quarter is added in the Task Center's naming style ("FY27 - Q3")."""
    info = quarter_info(fy, q)
    mid = f"{info['start'][:8]}15"
    found = (await db.execute(select(Quarter).filter(
        Quarter.is_deleted == False, Quarter.start_date != None, Quarter.end_date != None,
        Quarter.start_date <= mid, Quarter.end_date >= mid,
    ).order_by(Quarter.id))).scalars().first()
    if not found:
        found = (await db.execute(select(Quarter).filter(
            Quarter.is_deleted == False, Quarter.fiscal_year == fy, Quarter.quarter_number == q,
        ).order_by(Quarter.id))).scalars().first()
    if found or not create:
        return found.id if found else None
    new = Quarter(
        name=f"FY{(fy + 1) % 100:02d} - Q{q}", label=info["label"], fiscal_year=fy, quarter_number=q,
        start_date=info["start"], end_date=info["end"],
        status=QuarterStatusEnum.active if info["status"] == "current" else QuarterStatusEnum.planning,
    )
    db.add(new)
    await db.flush()
    return new.id


# ----------------------------------------------------------------- overview

@router.get("/overview", response_model=APIResponse)
async def overview(
    fiscal_year: Optional[int] = Query(None),
    quarter: Optional[int] = Query(None),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Everything the Overview needs for one quarter (default: the current one)."""
    fy, q = (fiscal_year, quarter) if fiscal_year and quarter else current_quarter()
    check_quarter(fy, q)
    today = date.today().isoformat()

    goal = (await db.execute(
        select(CompanyQuarterGoal).filter(CompanyQuarterGoal.fiscal_year == fy, CompanyQuarterGoal.quarter_number == q, CompanyQuarterGoal.is_deleted == False)
    )).scalars().first()

    depts = list((await db.execute(
        select(TargetDepartment)
        .options(selectinload(TargetDepartment.hod), selectinload(TargetDepartment.members))
        .filter(TargetDepartment.is_deleted == False)
        .order_by(TargetDepartment.name)
    )).scalars().all())
    ids = [d.id for d in depts]

    targets = {
        t.department_id: t
        for t in (await db.execute(
            select(DepartmentQuarterTarget).filter(
                DepartmentQuarterTarget.department_id.in_(ids),
                DepartmentQuarterTarget.fiscal_year == fy,
                DepartmentQuarterTarget.quarter_number == q,
                DepartmentQuarterTarget.is_deleted == False,
            )
        )).scalars().all()
    } if ids else {}

    objs = await objectives_for(db, ids, fy, q)
    obj_ids = [o.id for o in objs]
    linked_tasks = await tasks_for(db, obj_ids)
    obj_updates = await updates_for(db, obj_ids)
    by_dept: Dict[int, List[DepartmentObjective]] = {}
    for o in objs:
        by_dept.setdefault(o.department_id, []).append(o)

    dept_codes = {d.id: dept_short_code(d) for d in depts}
    departments, new_targets, totals = [], [], {"objectives": 0, "items": 0, "done": 0, "overdue": 0}
    progress_values = []
    for d in depts:
        t = targets.get(d.id)
        tree = build_tree(by_dept.get(d.id, []), today, tasks=linked_tasks, dept_codes=dept_codes, updates=obj_updates)
        stats = summarize(tree)
        for k in totals:
            totals[k] += stats[k]
        if stats["progress"] is not None:
            progress_values.append(stats["progress"])
        unread = d.hod_id == current_user.id and is_unread_for_hod(t)
        if unread:
            new_targets.append({"department_id": d.id, "department_name": d.name, "objectives": stats["objectives"]})
        # Totals and progress above stay company-wide; department cards are strictly for people in them
        # (members, HOD, or Director/CEO). Never leak other departments' names to non-members.
        if can_see(current_user, d):
            departments.append({**dept_payload(d), **target_payload(t), **stats, "objectives_tree": tree, "new_for_me": unread})

    widgets = (await db.execute(
        select(CompanyWidget).filter(CompanyWidget.fiscal_year == fy, CompanyWidget.quarter_number == q, CompanyWidget.is_deleted == False)
        .order_by(CompanyWidget.sort_order, CompanyWidget.id)
    )).scalars().all()
    names = {d.id: d.name for d in depts}

    return success_response(data={
        "quarter": quarter_info(fy, q),
        "headline": goal.headline if goal else None,
        "widgets": [widget_payload(w, names) for w in widgets],
        "monthly_targets": [monthly_payload(m, names, current_user, depts) for m in await monthly_list(db)],
        "progress": round(sum(progress_values) / len(progress_values), 1) if progress_values else None,
        "totals": totals,
        "departments": departments,
        "department_count": len(depts),
        "new_targets_for_me": new_targets,
        "can_edit": is_director(current_user),
    }, message="Quarter overview fetched")


@router.put("/company/{fiscal_year}/{quarter}", response_model=APIResponse)
async def set_company_goal(
    fiscal_year: int,
    quarter: int,
    goal_in: CompanyGoalUpdate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    require_director(current_user)
    check_quarter(fiscal_year, quarter)
    goal = (await db.execute(
        select(CompanyQuarterGoal).filter(CompanyQuarterGoal.fiscal_year == fiscal_year, CompanyQuarterGoal.quarter_number == quarter)
    )).scalars().first()
    if not goal:
        goal = CompanyQuarterGoal(fiscal_year=fiscal_year, quarter_number=quarter)
        db.add(goal)
    goal.headline = (goal_in.headline or "").strip() or None
    goal.updated_by_id = current_user.id
    goal.is_deleted = False
    await db.commit()
    return success_response(data={"headline": goal.headline}, message="Quarter target saved")


# ----------------------------------------------------------------- departments

@router.get("/departments", response_model=APIResponse)
async def list_departments(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    depts = (await db.execute(
        select(TargetDepartment)
        .options(selectinload(TargetDepartment.hod), selectinload(TargetDepartment.members))
        .filter(TargetDepartment.is_deleted == False)
        .order_by(TargetDepartment.name)
    )).scalars().all()
    return success_response(
        data=[dept_payload(d) for d in depts if can_see(current_user, d)],
        message="Departments fetched",
    )


@router.post("/departments", response_model=APIResponse)
async def create_department(
    dept_in: DepartmentCreate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    require_director(current_user)
    name = dept_in.name.strip()
    clash = (await db.execute(
        select(TargetDepartment).filter(TargetDepartment.name.ilike(name), TargetDepartment.is_deleted == False)
    )).scalars().first()
    if clash:
        raise HTTPException(status_code=400, detail="A department with this name already exists.")
    hod = (await load_users(db, [dept_in.hod_id]))[0] if dept_in.hod_id else None
    members = await load_users(db, [i for i in dept_in.member_ids if i != dept_in.hod_id])
    sc = normalize_short_code(dept_in.short_code)
    await check_short_code_free(db, sc)
    dept = TargetDepartment(name=name, short_code=sc, hod=hod, created_by_id=current_user.id, members=members)
    db.add(dept)
    await db.commit()
    dept = await get_department(db, dept.id)
    return success_response(data=dept_payload(dept), message="Department created")


@router.put("/departments/{dept_id}", response_model=APIResponse)
async def update_department(
    dept_id: int,
    dept_in: DepartmentUpdate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    require_director(current_user)
    dept = await get_department(db, dept_id)
    fields = dept_in.model_fields_set
    if "name" in fields and dept_in.name is not None:
        name = dept_in.name.strip()
        clash = (await db.execute(
            select(TargetDepartment).filter(TargetDepartment.name.ilike(name), TargetDepartment.id != dept_id, TargetDepartment.is_deleted == False)
        )).scalars().first()
        if clash:
            raise HTTPException(status_code=400, detail="A department with this name already exists.")
        dept.name = name
    if "short_code" in fields:
        new_code = normalize_short_code(dept_in.short_code)
        if new_code != dept_short_code(dept):
            await check_short_code_free(db, new_code, except_id=dept_id)
        dept.short_code = new_code
    if "hod_id" in fields:
        # set the relationship, not just the id: the session keeps loaded objects after commit
        dept.hod = (await load_users(db, [dept_in.hod_id]))[0] if dept_in.hod_id else None
    if "member_ids" in fields and dept_in.member_ids is not None:
        hod_id = dept.hod.id if dept.hod else None
        dept.members = await load_users(db, [i for i in dept_in.member_ids if i != hod_id])
    await db.commit()
    dept = await get_department(db, dept_id)
    return success_response(data=dept_payload(dept), message="Department saved")


@router.delete("/departments/{dept_id}", response_model=APIResponse)
async def delete_department(
    dept_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    require_director(current_user)
    dept = await get_department(db, dept_id)
    dept.is_deleted = True
    await db.commit()
    return success_response(message="Department deleted")


@router.post("/departments/{dept_id}/restore", response_model=APIResponse)
async def restore_department(
    dept_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Undo a delete. Deleting only hides the department, so its targets and objectives come back too."""
    require_director(current_user)
    dept = (await db.execute(select(TargetDepartment).filter(TargetDepartment.id == dept_id))).scalars().first()
    if not dept:
        raise HTTPException(status_code=404, detail="Department not found.")
    if dept.is_deleted:
        clash = (await db.execute(
            select(TargetDepartment).filter(TargetDepartment.name.ilike(dept.name), TargetDepartment.id != dept_id, TargetDepartment.is_deleted == False)
        )).scalars().first()
        if clash:
            raise HTTPException(status_code=400, detail="Another department now has this name. Rename it first, then undo.")
        await check_short_code_free(db, normalize_short_code(dept.short_code), except_id=dept_id)  # only a typed code must be unique
        dept.is_deleted = False
        await db.commit()
    dept = await get_department(db, dept_id)
    return success_response(data=dept_payload(dept), message="Department restored")


@router.get("/departments/{dept_id}", response_model=APIResponse)
async def department_detail(
    dept_id: int,
    fiscal_year: Optional[int] = Query(None),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """One department with all four quarters of a financial year (default: the current FY)."""
    dept = await get_department(db, dept_id)
    require_see(current_user, dept)
    can_view_dept = True
    fy = fiscal_year or current_quarter()[0]
    check_quarter(fy, 1)
    today = date.today().isoformat()

    objs = await objectives_for(db, [dept_id], fy)

    targets = {
        t.quarter_number: t
        for t in (await db.execute(
            select(DepartmentQuarterTarget).filter(
                DepartmentQuarterTarget.department_id == dept_id,
                DepartmentQuarterTarget.fiscal_year == fy,
                DepartmentQuarterTarget.is_deleted == False,
            )
        )).scalars().all()
    }
    obj_ids = [o.id for o in objs]
    linked_tasks = await tasks_for(db, obj_ids)
    obj_updates = await updates_for(db, obj_ids)
    is_hod = dept.hod_id == current_user.id
    planner = can_plan(current_user, dept)

    quarters = []
    for q in (1, 2, 3, 4):
        t = targets.get(q)
        tree = build_tree(
            [o for o in objs if o.quarter_number == q],
            today,
            tasks=linked_tasks,
            dept_codes={dept.id: dept_short_code(dept)},
            updates=obj_updates,
            can_plan_dept=planner,
            user_id=current_user.id,
        )
        if not can_view_dept:
            tree = _filter_unassigned_tree(tree)
        quarters.append({
            **quarter_info(fy, q),
            **target_payload(t if can_view_dept else None),
            **summarize(tree),
            "objectives_tree": tree,
            "new_for_me": is_hod and is_unread_for_hod(t),
        })

    return success_response(data={
        **dept_payload(dept),
        "me": current_user.id,
        "fiscal_year": fy,
        "fy_label": f"FY {fy}-{str(fy + 1)[-2:]}",
        "current": dict(zip(("fiscal_year", "quarter_number"), current_quarter())),
        "quarters": quarters,
        "permissions": {
            "is_director": is_director(current_user),
            "is_hod": is_hod,
            "can_plan": planner,
        },
    }, message="Department fetched")


@router.put("/departments/{dept_id}/quarters/{fiscal_year}/{quarter}", response_model=APIResponse)
async def update_quarter_target(
    dept_id: int,
    fiscal_year: int,
    quarter: int,
    target_in: QuarterTargetUpdate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Director, HOD, or department member writes the message; Director marks the quarter result."""
    check_quarter(fiscal_year, quarter)
    dept = await get_department(db, dept_id)
    fields = target_in.model_fields_set

    # Writing message: Director, HOD, or member of the department can write/update the target
    if "message" in fields and not can_plan(current_user, dept):
        raise HTTPException(status_code=403, detail="You do not have permission to set targets for this department.")

    # Marking outcome/result: only Director can mark the official quarter outcome
    if ("outcome" in fields or "outcome_note" in fields) and not is_director(current_user):
        raise HTTPException(status_code=403, detail="Only the Director can mark the quarter outcome.")

    t = (await db.execute(
        select(DepartmentQuarterTarget).filter(
            DepartmentQuarterTarget.department_id == dept_id,
            DepartmentQuarterTarget.fiscal_year == fiscal_year,
            DepartmentQuarterTarget.quarter_number == quarter,
        )
    )).scalars().first()
    if not t:
        t = DepartmentQuarterTarget(department_id=dept_id, fiscal_year=fiscal_year, quarter_number=quarter)
        db.add(t)
    t.is_deleted = False
    now = datetime.utcnow()
    message_changed = False

    if "message" in fields:
        new_message = (target_in.message or "").strip() or None
        if new_message != t.message:
            t.message = new_message
            t.message_updated_at = now
            t.message_updated_by_id = current_user.id
            message_changed = bool(new_message)

    if "outcome" in fields:
        if target_in.outcome and target_in.outcome not in OUTCOMES:
            raise HTTPException(status_code=400, detail="Result must be achieved, met_partly or not_met.")
        t.outcome = target_in.outcome or None
        t.outcome_set_by_id = current_user.id if target_in.outcome else None
        t.outcome_set_at = now if target_in.outcome else None
    if "outcome_note" in fields:
        t.outcome_note = (target_in.outcome_note or "").strip() or None

    if message_changed and dept.hod_id and dept.hod_id != current_user.id:
        label = quarter_info(fiscal_year, quarter)["label"]
        db.add(Notification(
            title="New target from the Director",
            message=f"{dept.name} · {label}: read the target and set your objectives.",
            type=NotificationTypeEnum.project_update,
            user_id=dept.hod_id,
            link=f"/departments?id={dept.id}",
        ))

    await db.commit()
    return success_response(data=target_payload(t), message="Quarter target saved")


@router.post("/departments/{dept_id}/quarters/{fiscal_year}/{quarter}/seen", response_model=APIResponse)
async def mark_target_seen(
    dept_id: int,
    fiscal_year: int,
    quarter: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """The HOD has read the latest message; stop showing 'new target' on their dashboard."""
    dept = await get_department(db, dept_id)
    if dept.hod_id != current_user.id:
        return success_response(message="Nothing to mark")
    t = (await db.execute(
        select(DepartmentQuarterTarget).filter(
            DepartmentQuarterTarget.department_id == dept_id,
            DepartmentQuarterTarget.fiscal_year == fiscal_year,
            DepartmentQuarterTarget.quarter_number == quarter,
            DepartmentQuarterTarget.is_deleted == False,
        )
    )).scalars().first()
    if t:
        t.hod_seen_at = datetime.utcnow()
        await db.commit()
    return success_response(message="Marked as read")


# ----------------------------------------------------------------- objectives

async def get_objective(db: AsyncSession, obj_id: int) -> DepartmentObjective:
    o = (await db.execute(
        select(DepartmentObjective).filter(DepartmentObjective.id == obj_id, DepartmentObjective.is_deleted == False)
    )).scalars().first()
    if not o:
        raise HTTPException(status_code=404, detail="Objective not found.")
    return o


@router.post("/objectives", response_model=APIResponse)
async def create_objective(
    obj_in: ObjectiveCreate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    check_quarter(obj_in.fiscal_year, obj_in.quarter_number)
    dept = await get_department(db, obj_in.department_id)
    if not can_plan(current_user, dept):
        raise HTTPException(status_code=403, detail="Only the HOD of this department or the Director can add objectives.")
    parent = None
    if obj_in.parent_id:
        parent = await get_objective(db, obj_in.parent_id)
        if (parent.department_id, parent.fiscal_year, parent.quarter_number) != (dept.id, obj_in.fiscal_year, obj_in.quarter_number):
            raise HTTPException(status_code=400, detail="The parent objective belongs to another department or quarter.")
        if parent.parent_id:
            raise HTTPException(status_code=400, detail="Sub-objectives cannot have their own sub-objectives. Add tasks from the Task center instead.")
    if obj_in.owner_id:
        await load_users(db, [obj_in.owner_id])
    project_id = obj_in.project_id if obj_in.project_id else (parent.project_id if parent else None)
    if project_id:
        proj = (await db.execute(select(Project).filter(Project.id == project_id, Project.is_deleted == False))).scalars().first()
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found.")
    # the number is taken from a locked counter, so two people adding at once never get the same code
    if parent:
        seq = await cos_codes.next_child_seq(db, parent.id)
    else:
        seq = await cos_codes.next_objective_seq(db, dept.id, obj_in.fiscal_year, obj_in.quarter_number)
    o = DepartmentObjective(
        department_id=dept.id,
        fiscal_year=obj_in.fiscal_year,
        quarter_number=obj_in.quarter_number,
        parent_id=obj_in.parent_id,
        title=obj_in.title.strip(),
        description=(obj_in.description or "").strip() or None,
        owner_id=obj_in.owner_id,
        project_id=project_id,
        deadline=obj_in.deadline,
        status="not_started",
        progress=0.0,
        seq=seq,
        sort_order=seq,
        created_by_id=current_user.id,
    )
    db.add(o)
    await db.flush()
    if obj_in.owner_id and obj_in.owner_id != current_user.id:
        db.add(Notification(
            title="New objective for you" if not obj_in.parent_id else "New sub-objective for you",
            message=f"{dept.name}: {o.title}",
            type=NotificationTypeEnum.task_assigned,
            user_id=obj_in.owner_id,
            link=f"/departments?id={dept.id}",
        ))
    await db.commit()
    code = await cos_codes.objective_full_code(db, o, dept)
    return success_response(data={"id": o.id, "code": code.split("-", 1)[-1], "full_code": code}, message="Objective added")


PRIORITY_RANK = {"P1": 1, "P2": 2, "P3": 3}


def _iter_open_tasks_tree(task_nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten linked tasks & nested subtasks returning only unfinished ones."""
    out: List[Dict[str, Any]] = []
    for t in task_nodes or []:
        if not t.get("done"):
            out.append(t)
        if t.get("subtasks"):
            out.extend(_iter_open_tasks_tree(t["subtasks"]))
    return out


async def _node_recipients_map(
    db: AsyncSession,
    nodes: List[Dict[str, Any]],
) -> Dict[int, set]:
    """Compute {node_id: set(user_id)} for leaf/open nodes: owner + open task assignees, or all active users if unassigned."""
    if not nodes:
        return {}
    out: Dict[int, set] = {}
    needs_all_active: List[int] = []
    for n in nodes:
        if n.get("status") == "done":
            out[n["id"]] = set()
            continue
        owner_id = (n.get("owner") or {}).get("id")
        open_tasks = _iter_open_tasks_tree(n.get("tasks") or [])
        uids = {owner_id} if owner_id else set()
        has_unassigned_task = False
        for t in open_tasks:
            aid = (t.get("assignee") or {}).get("id")
            if aid:
                uids.add(aid)
            else:
                has_unassigned_task = True
        is_unassigned = (owner_id is None and (not open_tasks or has_unassigned_task)) or has_unassigned_task
        out[n["id"]] = uids
        if is_unassigned:
            needs_all_active.append(n["id"])
    if needs_all_active:
        all_active_ids = set((await db.execute(
            select(User.id).where(User.is_deleted == False, User.is_active == True)
        )).scalars().all())
        for nid in needs_all_active:
            out[nid].update(all_active_ids)
    return out


async def priority_recipients(db: AsyncSession, objectives: List[DepartmentObjective]) -> Dict[int, set]:
    """{objective_id: user ids who should see its priority}.
    When a main objective has sub-objectives, recipients are resolved from its OPEN sub-objectives
    (and any open direct tasks) so users who finished their sub-objective stop being notified and
    unassigned checks happen per sub-objective rather than broadcasting the whole parent."""
    if not objectives:
        return {}
    scopes = sorted({(o.department_id, o.fiscal_year, o.quarter_number) for o in objectives})
    node_by_id: Dict[int, Dict[str, Any]] = {}
    for did, fy, q in scopes:
        objs = await objectives_for(db, [did], fy, q)
        if not objs:
            continue
        tree = build_tree(objs, date.today().isoformat(), tasks=await tasks_for(db, [x.id for x in objs]))

        def walk(ns):
            for n in ns:
                node_by_id[n["id"]] = n
                walk(n["children"])
        walk(tree)

    leaf_nodes: List[Dict[str, Any]] = []
    for o in objectives:
        n = node_by_id.get(o.id)
        if not n or n.get("status") == "done":
            continue
        kids = n.get("children") or []
        if kids:
            def collect_leaves(children_list):
                for c in children_list:
                    if c.get("children"):
                        collect_leaves(c["children"])
                    else:
                        leaf_nodes.append(c)
            collect_leaves(kids)
            # Include parent itself if it has open direct tasks
            if _iter_open_tasks_tree(n.get("tasks") or []):
                leaf_nodes.append({**n, "children": []})
        else:
            leaf_nodes.append(n)

    leaf_recips = await _node_recipients_map(db, leaf_nodes)

    out: Dict[int, set] = {}
    for o in objectives:
        n = node_by_id.get(o.id)
        if not n or n.get("status") == "done":
            out[o.id] = set()
            continue
        kids = n.get("children") or []
        if kids:
            uids: set = set()
            def gather(children_list):
                for c in children_list:
                    if c.get("children"):
                        gather(c["children"])
                    elif c.get("status") != "done":
                        uids.update(leaf_recips.get(c["id"], set()))
            gather(kids)
            if _iter_open_tasks_tree(n.get("tasks") or []):
                # Only direct open tasks on parent
                open_direct = _iter_open_tasks_tree(n.get("tasks") or [])
                for t in open_direct:
                    aid = (t.get("assignee") or {}).get("id")
                    if aid:
                        uids.add(aid)
                    else:
                        uids.update(leaf_recips.get(n["id"], set()))
            out[o.id] = {u for u in uids if u}
        else:
            out[o.id] = {u for u in leaf_recips.get(n["id"], set()) if u}
    return out


async def _set_priority(db: AsyncSession, o: DepartmentObjective, dept: TargetDepartment, new: Optional[str], by: User) -> None:
    """CEO only (checked by the caller). Setting or raising a priority notifies each concerned user
    on their open sub-objectives (or directly on the objective when it has no sub-objectives)."""
    old = o.priority
    new = new or None
    if new == old:
        return
    o.priority = new
    o.priority_set_at = datetime.utcnow() if new else None
    o.priority_set_by_id = by.id if new else None
    raised = bool(new) and (old is None or PRIORITY_RANK[new] < PRIORITY_RANK[old])
    if not raised:
        return

    objs = await objectives_for(db, [o.department_id], o.fiscal_year, o.quarter_number)
    # Reflect the new priority in memory before building the tree
    for item in objs:
        if item.id == o.id:
            item.priority = new
    tree = build_tree(objs, date.today().isoformat(), tasks=await tasks_for(db, [x.id for x in objs]), dept_codes={dept.id: dept_short_code(dept)})
    node_by_id: Dict[int, Dict[str, Any]] = {}
    def walk(ns):
        for n in ns:
            node_by_id[n["id"]] = n
            walk(n["children"])
    walk(tree)

    who = by.full_name or by.email
    n = node_by_id.get(o.id)
    if not n or n.get("status") == "done":
        return

    kids = n.get("children") or []
    if kids:
        open_leaves: List[Dict[str, Any]] = []
        def collect_open(children_list):
            for c in children_list:
                if c.get("children"):
                    collect_open(c["children"])
                elif c.get("status") != "done":
                    open_leaves.append(c)
        collect_open(kids)
        recips_map = await _node_recipients_map(db, open_leaves)
        notified_pairs = set()
        for leaf in open_leaves:
            eff_p = leaf.get("priority") if leaf.get("priority") in PRIORITY_RANK else new
            for uid in sorted(recips_map.get(leaf["id"], set()) - {by.id}):
                if (uid, leaf["id"]) in notified_pairs:
                    continue
                notified_pairs.add((uid, leaf["id"]))
                db.add(Notification(
                    title=f"{eff_p} priority: {leaf['full_code']}",
                    message=f'{who} marked "{o.title}" as {new} priority — sub-objective: "{leaf["title"]}".',
                    type=NotificationTypeEnum.priority,
                    user_id=uid,
                    link=cos_codes.objective_link(o.department_id, leaf["id"]),
                ))
        # Direct open tasks attached directly to parent (if any)
        open_direct = _iter_open_tasks_tree(n.get("tasks") or [])
        if open_direct:
            direct_recips = (await _node_recipients_map(db, [n])).get(n["id"], set()) - {by.id}
            code = n.get("full_code") or await cos_codes.objective_full_code(db, o, dept)
            for uid in sorted(direct_recips):
                if (uid, o.id) in notified_pairs:
                    continue
                db.add(Notification(
                    title=f"{new} priority: {code}",
                    message=f'{who} marked "{o.title}" as {new} priority.',
                    type=NotificationTypeEnum.priority,
                    user_id=uid,
                    link=cos_codes.objective_link(o.department_id, o.id),
                ))
        return

    recipients = (await _node_recipients_map(db, [n])).get(n["id"], set()) - {by.id}
    code = n.get("full_code") or await cos_codes.objective_full_code(db, o, dept)
    for uid in sorted(recipients):
        db.add(Notification(
            title=f"{new} priority: {code}",
            message=f"{who} marked \"{o.title}\" as {new} priority.",
            type=NotificationTypeEnum.priority,
            user_id=uid,
            link=cos_codes.objective_link(o.department_id, o.id),
        ))


@router.put("/objectives/{obj_id}", response_model=APIResponse)
async def update_objective(
    obj_id: int,
    obj_in: ObjectiveUpdate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    o = await get_objective(db, obj_id)
    dept = await get_department(db, o.department_id)
    planner = can_plan(current_user, dept)
    owner = o.owner_id == current_user.id
    if not owner and o.parent_id:
        parent_obj = await get_objective(db, o.parent_id)
        if parent_obj.owner_id == current_user.id:
            owner = True
    is_task_assignee = False
    if not planner and not owner:
        assigned_link = (await db.execute(
            select(ObjectiveTask.id)
            .join(Task, Task.id == ObjectiveTask.task_id)
            .filter(
                ObjectiveTask.objective_id == o.id,
                ObjectiveTask.is_deleted == False,
                Task.is_deleted == False,
                Task.assigned_to_id == current_user.id,
            )
        )).first()
        is_task_assignee = bool(assigned_link)
    fields = obj_in.model_fields_set
    is_dept_hod = dept.hod_id == current_user.id
    can_progress = owner or is_task_assignee
    if "priority" in fields and not (is_ceo(current_user) or owner or is_dept_hod or planner or is_task_assignee):
        raise HTTPException(status_code=403, detail="Only the CEO, department HOD, or assigned owner/member can set priorities.")
    if not planner:
        allowed_fields = {"status", "progress", "priority"} if can_progress else set()
        if owner:
            allowed_fields = {"status", "progress", "project_id", "owner_id", "priority"}
        if not can_progress or not (fields <= allowed_fields):
            raise HTTPException(status_code=403, detail="You can only update progress, priority, or reassign targets assigned to you.")

    if "title" in fields and obj_in.title is not None:
        o.title = obj_in.title.strip()
    if "description" in fields:
        o.description = (obj_in.description or "").strip() or None
    if "owner_id" in fields:
        if obj_in.owner_id:
            await load_users(db, [obj_in.owner_id])
        o.owner_id = obj_in.owner_id or None
    if "project_id" in fields:
        if obj_in.project_id:
            proj = (await db.execute(select(Project).filter(Project.id == obj_in.project_id, Project.is_deleted == False))).scalars().first()
            if not proj:
                raise HTTPException(status_code=404, detail="Project not found.")
            o.project_id = obj_in.project_id
        else:
            o.project_id = None
    if "deadline" in fields:
        new_dl = (obj_in.deadline or None)
        if o.deadline and new_dl != o.deadline:
            raise HTTPException(status_code=400, detail="Use Extend deadline and give a reason.")
        if new_dl and not o.deadline:
            o.deadline = new_dl
            add_entry(db, "objective", o.id, "date_change", current_user.id, old_date=None, new_date=new_dl, text="Deadline set")
    if "status" in fields and obj_in.status is not None:
        reopened = o.status == "done" and obj_in.status != "done"
        o.status = obj_in.status
        if obj_in.status == "done":
            o.progress = 100.0
            o.progress_manual = True
        elif reopened:
            # leaving "done" hands the percentage back to the tasks / sub-objectives (a bare objective starts again at 0)
            o.progress_manual = False
            if (o.progress or 0) >= 100:
                o.progress = 0.0
    if "progress" in fields and obj_in.progress is not None:
        o.progress = obj_in.progress
        o.progress_manual = True
        if obj_in.progress >= 100:
            o.status = "done"
        elif o.status == "done" or (o.status == "not_started" and obj_in.progress > 0):
            o.status = "in_progress"
    if o.status == "done" and ("status" in fields or "progress" in fields):
        from sqlalchemy import update as sa_update_notif
        obj_link = cos_codes.objective_link(o.department_id, o.id)
        await db.execute(
            sa_update_notif(Notification)
            .where(
                Notification.user_id == current_user.id,
                Notification.type == NotificationTypeEnum.priority,
                Notification.is_read == False,
                Notification.link == obj_link,
            )
            .values(is_read=True)
        )
    if "priority" in fields:
        await _set_priority(db, o, dept, obj_in.priority, current_user)
    await db.commit()
    return success_response(data={"id": o.id}, message="Objective saved")


@router.delete("/objectives/{obj_id}", response_model=APIResponse)
async def delete_objective(
    obj_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    o = await get_objective(db, obj_id)
    dept = await get_department(db, o.department_id)
    if not can_plan(current_user, dept):
        raise HTTPException(status_code=403, detail="Only the HOD of this department or the Director can delete objectives.")
    o.is_deleted = True
    kids = (await db.execute(
        select(DepartmentObjective).filter(DepartmentObjective.parent_id == o.id, DepartmentObjective.is_deleted == False)
    )).scalars().all()
    for k in kids:
        k.is_deleted = True
    await db.commit()
    return success_response(message="Objective deleted")


@router.get("/objectives/{obj_id}", response_model=APIResponse)
async def objective_detail(
    obj_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """One objective for the side panel: where it sits, its sub-objectives and its updates."""
    o = await get_objective(db, obj_id)
    dept = await get_department(db, o.department_id)
    if not can_see(current_user, dept) and o.owner_id is not None:
        raise HTTPException(status_code=403, detail="You are not part of this department.")
    today = date.today().isoformat()
    all_objs = await objectives_for(db, [dept.id], o.fiscal_year, o.quarter_number)
    code_map = {x.id: cos_codes.objective_code(x, {y.id: y for y in all_objs}) for x in all_objs}
    dcode = dept_short_code(dept)

    planner = can_plan(current_user, dept)
    family = [x for x in all_objs if x.id == o.id or x.parent_id == o.id or (o.parent_id and x.id == o.parent_id)]
    node = build_tree(
        family,
        today,
        root_ids=[o.id],
        tasks=await tasks_for(db, [x.id for x in family]),
        dept_codes={dept.id: dcode},
        can_plan_dept=planner,
        user_id=current_user.id,
    )[0]
    parent = await get_objective(db, o.parent_id) if o.parent_id else None
    target = (await db.execute(
        select(DepartmentQuarterTarget).filter(
            DepartmentQuarterTarget.department_id == dept.id,
            DepartmentQuarterTarget.fiscal_year == o.fiscal_year,
            DepartmentQuarterTarget.quarter_number == o.quarter_number,
            DepartmentQuarterTarget.is_deleted == False,
        )
    )).scalars().first()
    updates = (await db.execute(
        select(DepartmentObjectiveUpdate)
        .options(selectinload(DepartmentObjectiveUpdate.user))
        .filter(DepartmentObjectiveUpdate.objective_id == o.id, DepartmentObjectiveUpdate.is_deleted == False)
        .order_by(DepartmentObjectiveUpdate.created_at)
    )).scalars().all()
    return success_response(data={
        **node,
        "description": o.description,
        "level": "sub_objective" if o.parent_id else "objective",
        "department": {
            "id": dept.id,
            "name": dept.name,
            "short_code": dept_short_code(dept),
            "hod": user_brief(dept.hod),
            "members": [user_brief(m) for m in dept.members if not m.is_deleted],
        },
        "quarter": quarter_info(o.fiscal_year, o.quarter_number),
        "director_message": target.message if target else None,
        "parent": {"id": parent.id, "title": parent.title, "code": code_map.get(parent.id), "full_code": cos_codes.full(dcode, code_map.get(parent.id)), "project_id": parent.project_id} if parent else None,
        "updates": [
            {"id": u.id, "user": user_brief(u.user), "text": u.text, "created_at": _iso_utc(u.created_at)}
            for u in updates
        ],
        "permissions": {
            "can_plan": planner,
            "can_update_progress": node["can_update_progress"],
            "can_edit_project": planner or (o.owner_id == current_user.id),
            "can_post": can_post_update(current_user, dept, o),
        },
    }, message="Objective fetched")


def can_post_update(user: User, dept: TargetDepartment, o: DepartmentObjective) -> bool:
    return can_plan(user, dept) or o.owner_id == user.id or any(m.id == user.id for m in dept.members)


@router.post("/objectives/{obj_id}/updates", response_model=APIResponse)
async def post_objective_update(
    obj_id: int,
    update_in: ObjectiveUpdatePost,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    o = await get_objective(db, obj_id)
    dept = await get_department(db, o.department_id)
    if not can_post_update(current_user, dept, o):
        raise HTTPException(status_code=403, detail="Only people in this department can post updates here.")
    u = DepartmentObjectiveUpdate(objective_id=o.id, user_id=current_user.id, text=update_in.text.strip())
    db.add(u)
    base_recipients = {o.owner_id, dept.hod_id} - {None, current_user.id}
    for uid in base_recipients:
        db.add(Notification(
            title="New update on an objective",
            message=f"{current_user.full_name or current_user.email} on \"{o.title}\": {u.text[:120]}",
            type=NotificationTypeEnum.project_update,
            user_id=uid,
            link=f"/departments?id={dept.id}&objective={o.id}",
        ))
    mentioned = await extract_mentioned_users(db, u.text)
    for mu in mentioned:
        if mu.id != current_user.id and mu.id not in base_recipients:
            db.add(Notification(
                title=f"Tagged in objective by {current_user.full_name or current_user.email}",
                message=f"{current_user.full_name or 'A teammate'} tagged you on \"{o.title}\": {u.text[:120]}",
                type=NotificationTypeEnum.project_update,
                user_id=mu.id,
                link=f"/departments?id={dept.id}&objective={o.id}",
            ))
    await db.commit()
    await publish_live_event("objective_updated", {"objective_id": o.id, "department_id": dept.id, "actor_id": current_user.id})
    return success_response(data={"id": u.id}, message="Update posted")


@router.post("/objectives/{obj_id}/deadline", response_model=APIResponse)
async def change_objective_deadline(
    obj_id: int,
    body: DeadlineChange,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Move an objective's deadline. A reason is required and stays on its timeline.
    Allowed for the HOD, the Director and the owner (of the objective, or of its parent)."""
    o = await get_objective(db, obj_id)
    dept = await get_department(db, o.department_id)
    parent_owner = None
    if o.parent_id:
        parent_owner = (await get_objective(db, o.parent_id)).owner_id
    if not (can_plan(current_user, dept) or current_user.id in (o.owner_id, parent_owner)):
        raise HTTPException(status_code=403, detail="Only the HOD, the Director or the owner can change this deadline.")
    new_date = clean_date(body.new_date)
    reason = clean_reason(body.reason)
    old = (o.deadline or "")[:10] or None
    if new_date == old:
        raise HTTPException(status_code=400, detail="That is already the deadline.")
    o.deadline = new_date
    add_entry(db, "objective", o.id, "date_change", current_user.id, old_date=old, new_date=new_date, text=reason)
    await db.commit()
    st = (await deadline_stats(db, "objective", [o.id])).get(o.id, {})
    return success_response(data={
        "id": o.id, "deadline": o.deadline, "original_deadline": st.get("original") or o.deadline, "deadline_changes": st.get("changes", 0),
    }, message="Deadline changed")


# ----------------------------------------------------------------- resolve a typed code

async def _find_in_quarter(db: AsyncSession, dept: TargetDepartment, fy: int, q: int, path: List[int]) -> Optional[Dict[str, Any]]:
    """Walk a code like [1, 2, 3, 1] down the stored numbers. Returns the objective chain and the task chain, or None."""
    top = (await db.execute(select(DepartmentObjective).filter(
        DepartmentObjective.department_id == dept.id, DepartmentObjective.fiscal_year == fy, DepartmentObjective.quarter_number == q,
        DepartmentObjective.parent_id == None, DepartmentObjective.seq == path[0], DepartmentObjective.is_deleted == False,
    ))).scalars().first()
    if not top:
        return None
    objectives = [top]
    tasks: List[Task] = []
    i = 1
    if i < len(path):
        sub = (await db.execute(select(DepartmentObjective).filter(
            DepartmentObjective.parent_id == top.id, DepartmentObjective.seq == path[i], DepartmentObjective.is_deleted == False,
        ))).scalars().first()
        if sub:
            objectives.append(sub)
            i += 1
    if i < len(path):
        link_task = (await db.execute(
            select(Task).join(ObjectiveTask, ObjectiveTask.task_id == Task.id).filter(
                ObjectiveTask.objective_id == objectives[-1].id, ObjectiveTask.seq == path[i],
                ObjectiveTask.is_deleted == False, Task.is_deleted == False,
            )
        )).scalars().first()
        if not link_task:
            return None
        tasks.append(link_task)
        i += 1
        while i < len(path):
            kids = (await db.execute(select(Task).filter(Task.parent_id == tasks[-1].id, Task.is_deleted == False).order_by(Task.id))).scalars().all()
            stored = await cos_codes.stored_child_seqs(db, [k.id for k in kids])
            if stored:  # 2.0 schema: subtasks keep their number
                hit = next((k for k in kids if stored.get(k.id) == path[i]), None)
            else:
                hit = kids[path[i] - 1] if path[i] <= len(kids) else None
            if hit is None:
                return None
            tasks.append(hit)
            i += 1
    return {"objectives": objectives, "tasks": tasks}


@router.get("/resolve", response_model=APIResponse)
async def resolve_code(
    code: str = Query(..., max_length=60),
    fiscal_year: Optional[int] = Query(None),
    quarter: Optional[int] = Query(None),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Turn a typed code (PROD-1.2.3, ##prod-1.2, PROD) into the item it names.
    A code is numbered inside one quarter. Without fiscal_year + quarter the current quarter is tried first, then newer to older."""
    parsed = cos_codes.parse_code(code)
    not_found = HTTPException(status_code=404, detail="No item with that code was found.")
    if not parsed:
        raise not_found
    dept_code, path = parsed
    depts = [d for d in (await db.execute(
        select(TargetDepartment).options(selectinload(TargetDepartment.hod), selectinload(TargetDepartment.members))
        .filter(TargetDepartment.is_deleted == False).order_by(TargetDepartment.id)
    )).scalars().all() if dept_short_code(d) == dept_code and can_see(current_user, d)]
    if not depts:
        raise not_found
    cur = current_quarter()

    if not path:  # the department itself
        dept = depts[0]
        fy, q = (fiscal_year, quarter) if fiscal_year and quarter else cur
        check_quarter(fy, q)
        objs = await objectives_for(db, [dept.id], fy, q)
        tree = build_tree(objs, date.today().isoformat(), tasks=await tasks_for(db, [x.id for x in objs]), dept_codes={dept.id: dept_code})
        return success_response(data={
            "kind": "department", "full_code": dept_code, "title": dept.name, "status": None,
            "progress": summarize(tree)["progress"], "deadline": None, "original_deadline": None, "priority": None, "owner": user_brief(dept.hod),
            "department": {"id": dept.id, "name": dept.name, "short_code": dept_code},
            "quarter": quarter_info(fy, q),
            "breadcrumb": [{"kind": "department", "code": dept_code, "full_code": dept_code, "title": dept.name, "id": dept.id}],
            "link": f"/departments?id={dept.id}", "can_edit": is_director(current_user),
        }, message="Code found")

    if fiscal_year and quarter:
        check_quarter(fiscal_year, quarter)
        quarters = [(fiscal_year, quarter)]
    else:
        have = {(fy, q) for fy, q in (await db.execute(
            select(DepartmentObjective.fiscal_year, DepartmentObjective.quarter_number)
            .filter(DepartmentObjective.department_id.in_([d.id for d in depts]), DepartmentObjective.is_deleted == False).distinct()
        )).all()}
        quarters = sorted(have, key=lambda fq: (fq != cur, -fq[0], -fq[1]))
    hit = None
    for dept in depts:
        for fy, q in quarters:
            found = await _find_in_quarter(db, dept, fy, q, path)
            if found:
                hit = (dept, fy, q, found)
                break
        if hit:
            break
    if not hit:
        raise not_found
    dept, fy, q, found = hit
    objectives, tasks = found["objectives"], found["tasks"]

    # progress and status come from the same roll-up the department page shows
    all_objs = await objectives_for(db, [dept.id], fy, q)
    tree = build_tree(all_objs, date.today().isoformat(), tasks=await tasks_for(db, [x.id for x in all_objs]), dept_codes={dept.id: dept_code},
                      can_plan_dept=can_plan(current_user, dept), user_id=current_user.id)
    nodes: Dict[int, Dict[str, Any]] = {}
    task_nodes: Dict[int, Dict[str, Any]] = {}

    def index(ns: List[Dict[str, Any]]):
        def walk_t(ts):
            for t in ts:
                task_nodes[t["id"]] = t
                walk_t(t.get("subtasks") or [])
        for n in ns:
            nodes[n["id"]] = n
            walk_t(n.get("tasks") or [])
            index(n.get("children") or [])
    index(tree)

    crumbs = [{"kind": "department", "code": dept_code, "full_code": dept_code, "title": dept.name, "id": dept.id}]
    for k, ob in enumerate(objectives):
        n = nodes.get(ob.id) or {}
        crumbs.append({"kind": "objective", "code": n.get("code"), "full_code": n.get("full_code"), "title": ob.title, "id": ob.id})
    for k, t in enumerate(tasks):
        n = task_nodes.get(t.id) or {}
        crumbs.append({"kind": "task", "code": n.get("code"), "full_code": n.get("full_code"), "title": t.title, "id": t.id})
    last = crumbs[-1]

    base = {
        "full_code": last["full_code"], "title": last["title"],
        "department": {"id": dept.id, "name": dept.name, "short_code": dept_code},
        "quarter": quarter_info(fy, q), "breadcrumb": crumbs,
    }
    if tasks:
        t = tasks[-1]
        n = task_nodes.get(t.id) or {}
        access = (await task_access(db, current_user, [t]))[t.id]
        stats = (await deadline_stats(db, "task", [t.id])).get(t.id, {})
        dl = (t.deadline or "")[:10] or None
        data = {**base, "kind": "task", "status": _status(t.status), "progress": float(t.progress or 0.0), "deadline": dl,
                "original_deadline": (t.original_deadline or "")[:10] or stats.get("original") or dl,
                # P1-P3 live on objectives: a task shows the priority of the objective it sits under.
                "priority": objectives[-1].priority if objectives else None,
                "task_priority": _status(t.priority) if t.priority else None,
                "owner": n.get("assignee") if n else user_brief(await db.get(User, t.assigned_to_id) if t.assigned_to_id else None),
                "scheduled_date": t.scheduled_date,
                "scheduled_start_time": t.scheduled_start_time,
                "scheduled_end_time": t.scheduled_end_time,
                "objective_id": objectives[-1].id, "task_id": t.id, "link": cos_codes.task_link(t.id),
                "can_edit": access["edit"]}
        if not n:
            data["full_code"] = last["full_code"] or ""
        return success_response(data=data, message="Code found")
    ob = objectives[-1]
    n = nodes.get(ob.id) or {}
    owner_ok = current_user.id == ob.owner_id
    return success_response(data={
        **base, "kind": "objective", "status": n.get("status"), "progress": n.get("progress"), "deadline": ob.deadline,
        "original_deadline": n.get("original_deadline") or ob.deadline, "priority": ob.priority,
        "owner": user_brief(ob.owner) if ob.owner_id else None,
        "objective_id": ob.id, "link": cos_codes.objective_link(dept.id, ob.id), "can_edit": can_plan(current_user, dept) or owner_ok,
    }, message="Code found")


@router.get("/deadlines", response_model=APIResponse)
async def deadlines(
    start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    everyone: bool = Query(False),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Objective deadlines between two dates for the dashboard calendar.

    Default: the caller's own items, unassigned items (shown to everyone), plus every item in departments they head.
    `everyone=true` (Director only): all departments.
    """
    ParentObj = aliased(DepartmentObjective)
    eff_deadline = func.coalesce(DepartmentObjective.deadline, ParentObj.deadline)
    stmt = (
        select(DepartmentObjective, eff_deadline.label("eff_deadline"))
        .outerjoin(ParentObj, (ParentObj.id == DepartmentObjective.parent_id) & (ParentObj.is_deleted == False))
        .options(selectinload(DepartmentObjective.owner))
        .join(TargetDepartment, TargetDepartment.id == DepartmentObjective.department_id)
        .filter(
            DepartmentObjective.is_deleted == False,
            TargetDepartment.is_deleted == False,
            eff_deadline != None,
            eff_deadline >= start,
            eff_deadline <= end,
        )
    )
    if not (everyone and is_director(current_user)):
        hod_of = select(TargetDepartment.id).filter(TargetDepartment.hod_id == current_user.id, TargetDepartment.is_deleted == False)
        stmt = stmt.filter(
            (DepartmentObjective.owner_id == current_user.id)
            | (DepartmentObjective.owner_id == None)
            | (DepartmentObjective.department_id.in_(hod_of))
        )
    rows = (await db.execute(stmt.order_by(eff_deadline))).all()
    objs = [r[0] for r in rows]
    eff_dl_map = {r[0].id: r[1] for r in rows}
    depts = {d.id: d.name for d in (await db.execute(select(TargetDepartment).filter(TargetDepartment.id.in_({o.department_id for o in objs} or {0})))).scalars().all()}
    # parents' progress depends on their children, which may fall outside the date range
    parent_ids = [o.id for o in objs if o.parent_id is None]
    kids: Dict[int, List[DepartmentObjective]] = {}
    if parent_ids:
        for k in (await db.execute(select(DepartmentObjective).filter(DepartmentObjective.parent_id.in_(parent_ids), DepartmentObjective.is_deleted == False))).scalars().all():
            kids.setdefault(k.parent_id, []).append(k)
    today = date.today().isoformat()
    items = []
    for o in objs:
        ks = kids.get(o.id, [])
        progress = round(sum(leaf_progress(k) for k in ks) / len(ks), 1) if ks else leaf_progress(o)
        done = progress >= 100
        dl = eff_dl_map.get(o.id) or o.deadline
        items.append({
            "id": o.id,
            "title": o.title,
            "deadline": dl,
            "level": "sub_objective" if o.parent_id else "objective",
            "department": {"id": o.department_id, "name": depts.get(o.department_id)},
            "owner": user_brief(o.owner),
            "progress": progress,
            "status": "done" if done else (o.status or "not_started"),
            "overdue": bool(dl and dl < today and not done),
            "mine": o.owner_id == current_user.id,
        })
    return success_response(data=items, message="Deadlines fetched")


# ----------------------------------------------------------------- company target widgets

def widget_payload(w: CompanyWidget, dept_names: Dict[int, str]) -> Dict[str, Any]:
    span = (w.base or 0) - (w.target or 0) if w.lower_is_better else (w.target or 0) - (w.base or 0)
    moved = (w.base or 0) - (w.current or 0) if w.lower_is_better else (w.current or 0) - (w.base or 0)
    if w.kind == "milestone":
        progress = 100.0 if (w.current or 0) >= 1 else 0.0
    else:
        progress = max(0.0, min(100.0, moved / span * 100)) if span else (100.0 if moved >= 0 and w.current == w.target else 0.0)
    return {
        "id": w.id, "title": w.title, "kind": w.kind or "number", "unit": w.unit,
        "base": w.base or 0, "current": w.current or 0, "target": w.target or 0,
        "lower_is_better": bool(w.lower_is_better), "note": w.note, "progress": round(progress, 1),
        "department": {"id": w.department_id, "name": dept_names.get(w.department_id)} if w.department_id else None,
    }


async def get_widget(db: AsyncSession, wid: int) -> CompanyWidget:
    w = (await db.execute(select(CompanyWidget).filter(CompanyWidget.id == wid, CompanyWidget.is_deleted == False))).scalars().first()
    if not w:
        raise HTTPException(status_code=404, detail="Widget not found.")
    return w


async def dept_names_for(db: AsyncSession) -> Dict[int, str]:
    return {d.id: d.name for d in (await db.execute(select(TargetDepartment).filter(TargetDepartment.is_deleted == False))).scalars().all()}


@router.post("/widgets", response_model=APIResponse)
async def create_widget(w_in: WidgetCreate, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    require_director(current_user)
    check_quarter(w_in.fiscal_year, w_in.quarter_number)
    if w_in.department_id:
        await get_department(db, w_in.department_id)
    count = len((await db.execute(select(CompanyWidget.id).filter(
        CompanyWidget.fiscal_year == w_in.fiscal_year, CompanyWidget.quarter_number == w_in.quarter_number, CompanyWidget.is_deleted == False
    ))).all())
    w = CompanyWidget(**w_in.model_dump(), sort_order=count, updated_by_id=current_user.id)
    w.title = w.title.strip()
    db.add(w)
    await db.commit()
    return success_response(data=widget_payload(w, await dept_names_for(db)), message="Widget added")


@router.put("/widgets/order", response_model=APIResponse)
async def reorder_widgets(order: WidgetOrder, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    require_director(current_user)
    rows = {w.id: w for w in (await db.execute(select(CompanyWidget).filter(CompanyWidget.id.in_(order.ids or [0]), CompanyWidget.is_deleted == False))).scalars().all()}
    for i, wid in enumerate(order.ids):
        if wid in rows:
            rows[wid].sort_order = i
    await db.commit()
    return success_response(message="Order saved")


@router.put("/widgets/{wid}", response_model=APIResponse)
async def update_widget(wid: int, w_in: WidgetUpdate, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    require_director(current_user)
    w = await get_widget(db, wid)
    data = w_in.model_dump(exclude_unset=True)
    if data.get("department_id"):
        await get_department(db, data["department_id"])
    for k, v in data.items():
        setattr(w, k, v.strip() if k == "title" and isinstance(v, str) else v)
    w.updated_by_id = current_user.id
    await db.commit()
    return success_response(data=widget_payload(w, await dept_names_for(db)), message="Widget saved")


@router.delete("/widgets/{wid}", response_model=APIResponse)
async def delete_widget(wid: int, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    require_director(current_user)
    w = await get_widget(db, wid)
    w.is_deleted = True
    await db.commit()
    return success_response(message="Widget deleted")


# ----------------------------------------------------------------- self-check

@router.get("/self-check", response_model=APIResponse)
async def self_check(db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    """Director only. Compares each table with the code, then tries a full write inside a
    transaction that is rolled back, so nothing is saved."""
    require_director(current_user)
    from app.db.base_class import Base
    from app.db.session import engine

    tables = ["cos_department", "cos_department_member", "cos_company_goal", "cos_quarter_target",
              "cos_objective", "cos_objective_update", "cos_company_widget", "cos_monthly_target", "cos_objective_task"]
    report: Dict[str, Any] = {"tables": {}, "write_test": None}

    def inspect_tables(sync_conn):
        insp = sa_inspect(sync_conn)
        have = set(insp.get_table_names())
        out = {}
        for name in tables:
            model = Base.metadata.tables[name]
            if name not in have:
                out[name] = {"ok": False, "problem": "table missing"}
                continue
            cols = {c["name"]: c for c in insp.get_columns(name)}
            missing = [c.name for c in model.columns if c.name not in cols]
            extra_required = [n for n, c in cols.items() if n not in model.c and not c["nullable"] and c.get("default") is None]
            out[name] = {"ok": not missing and not extra_required, "missing_columns": missing, "unknown_required_columns": extra_required}
        return out

    async with engine.connect() as conn:
        report["tables"] = await conn.run_sync(inspect_tables)
    async with engine.connect() as conn:
        trans = await conn.begin()
        step = "start"
        try:
            md = Base.metadata.tables
            step = "department"
            dep_id = (await conn.execute(md["cos_department"].insert().values(name="__self_check__", is_deleted=False).returning(md["cos_department"].c.id))).scalar()
            step = "quarter target"
            await conn.execute(md["cos_quarter_target"].insert().values(department_id=dep_id, fiscal_year=2000, quarter_number=1, message="x", is_deleted=False))
            step = "objective"
            oid = (await conn.execute(md["cos_objective"].insert().values(department_id=dep_id, fiscal_year=2000, quarter_number=1, title="x", deadline="2000-04-30", status="not_started", progress=0, sort_order=0, seq=1, is_deleted=False).returning(md["cos_objective"].c.id))).scalar()
            step = "sub-objective"
            await conn.execute(md["cos_objective"].insert().values(department_id=dep_id, fiscal_year=2000, quarter_number=1, parent_id=oid, title="y", seq=1, is_deleted=False))
            step = "objective update"
            await conn.execute(md["cos_objective_update"].insert().values(objective_id=oid, user_id=current_user.id, text="x", is_deleted=False))
            step = "company widget"
            await conn.execute(md["cos_company_widget"].insert().values(fiscal_year=2000, quarter_number=1, title="x", kind="money", is_deleted=False))
            step = "monthly target"
            await conn.execute(md["cos_monthly_target"].insert().values(title="x", kind="number", target=1, current=0, due_date="2000-04-30", department_id=dep_id, is_deleted=False))
            step = "task link"
            any_task = (await conn.execute(sa_text("SELECT id FROM task WHERE id NOT IN (SELECT task_id FROM cos_objective_task) LIMIT 1"))).scalar()
            if any_task:
                await conn.execute(md["cos_objective_task"].insert().values(objective_id=oid, task_id=any_task, seq=2, is_deleted=False))
            report["write_test"] = {"ok": True}
        except Exception as e:
            report["write_test"] = {"ok": False, "failed_at": step, "error": f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"}
        finally:
            await trans.rollback()

    report["ok"] = all(t["ok"] for t in report["tables"].values()) and report["write_test"]["ok"]
    return success_response(data=report, message="Self-check finished")


# ----------------------------------------------------------------- monthly targets (right side of the Overview)

async def monthly_list(db: AsyncSession) -> List[MonthlyTarget]:
    return list((await db.execute(
        select(MonthlyTarget).filter(MonthlyTarget.is_deleted == False).order_by(MonthlyTarget.due_date, MonthlyTarget.sort_order, MonthlyTarget.id)
    )).scalars().all())


def monthly_payload(m: MonthlyTarget, dept_names: Dict[int, str], user: User, depts: List[TargetDepartment]) -> Dict[str, Any]:
    if m.kind == "milestone":
        progress = 100.0 if (m.current or 0) >= 1 else 0.0
    else:
        progress = max(0.0, min(100.0, (m.current or 0) / m.target * 100)) if m.target else 0.0
    dept = next((d for d in depts if d.id == m.department_id), None)
    can_update = is_director(user) or bool(dept and dept.hod_id == user.id)
    return {
        "id": m.id, "title": m.title, "kind": m.kind or "number", "unit": m.unit,
        "target": m.target or 0, "current": m.current or 0, "due_date": m.due_date, "note": m.note,
        "progress": round(progress, 1),
        "overdue": m.due_date < date.today().isoformat() and progress < 100,
        "department": {"id": m.department_id, "name": dept_names.get(m.department_id)} if m.department_id else None,
        "can_update": can_update,
    }


async def all_depts(db: AsyncSession) -> List[TargetDepartment]:
    return list((await db.execute(select(TargetDepartment).filter(TargetDepartment.is_deleted == False))).scalars().all())


async def get_monthly(db: AsyncSession, mid: int) -> MonthlyTarget:
    m = (await db.execute(select(MonthlyTarget).filter(MonthlyTarget.id == mid, MonthlyTarget.is_deleted == False))).scalars().first()
    if not m:
        raise HTTPException(status_code=404, detail="Target not found.")
    return m


@router.get("/monthly-targets", response_model=APIResponse)
async def list_monthly_targets(db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    depts = await all_depts(db)
    names = {d.id: d.name for d in depts}
    return success_response(data=[monthly_payload(m, names, current_user, depts) for m in await monthly_list(db)], message="Monthly targets fetched")


@router.post("/monthly-targets", response_model=APIResponse)
async def create_monthly_target(m_in: MonthlyTargetCreate, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    require_director(current_user)
    if m_in.department_id:
        await get_department(db, m_in.department_id)
    m = MonthlyTarget(**m_in.model_dump(), updated_by_id=current_user.id)
    m.title = m.title.strip()
    db.add(m)
    await db.commit()
    depts = await all_depts(db)
    return success_response(data=monthly_payload(m, {d.id: d.name for d in depts}, current_user, depts), message="Target added")


@router.put("/monthly-targets/{mid}", response_model=APIResponse)
async def update_monthly_target(mid: int, m_in: MonthlyTargetUpdate, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    """The Director can change anything. The responsible department's HOD can update the current value only."""
    m = await get_monthly(db, mid)
    data = m_in.model_dump(exclude_unset=True)
    if not is_director(current_user):
        dept = await get_department(db, m.department_id) if m.department_id else None
        if not (dept and dept.hod_id == current_user.id and set(data) <= {"current"}):
            raise HTTPException(status_code=403, detail="Only the Director, or the HOD of the responsible department (current value only), can change this.")
    if data.get("department_id"):
        await get_department(db, data["department_id"])
    for k, v in data.items():
        setattr(m, k, v.strip() if k == "title" and isinstance(v, str) else v)
    m.updated_by_id = current_user.id
    await db.commit()
    depts = await all_depts(db)
    return success_response(data=monthly_payload(m, {d.id: d.name for d in depts}, current_user, depts), message="Target saved")


@router.delete("/monthly-targets/{mid}", response_model=APIResponse)
async def delete_monthly_target(mid: int, db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    require_director(current_user)
    m = await get_monthly(db, mid)
    m.is_deleted = True
    await db.commit()
    return success_response(message="Target deleted")


# ----------------------------------------------------------------- Task Center links

@router.get("/linkable-objectives", response_model=APIResponse)
async def linkable_objectives(
    fiscal_year: Optional[int] = Query(None),
    quarter: Optional[int] = Query(None),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Objectives and sub-objectives the caller can attach a task to (their departments; all for the Director)."""
    fy, q = (fiscal_year, quarter) if fiscal_year and quarter else current_quarter()
    depts = [d for d in (await db.execute(
        select(TargetDepartment).options(selectinload(TargetDepartment.members))
        .filter(TargetDepartment.is_deleted == False).order_by(TargetDepartment.name)
    )).scalars().all() if can_see(current_user, d)]
    objs = await objectives_for(db, [d.id for d in depts], fy, q)
    dept_map = {d.id: d for d in depts}
    titles = {o.id: o.title for o in objs}
    objs_by_id = {o.id: o for o in objs}
    tq = await task_quarter_id(db, fy, q)

    # Count existing linked tasks per objective so we can compute next_task_code
    obj_ids = [o.id for o in objs]
    task_counts: Dict[int, int] = {}
    if obj_ids:
        link_rows = (await db.execute(
            select(ObjectiveTask.objective_id)
            .join(Task, Task.id == ObjectiveTask.task_id)
            .filter(ObjectiveTask.objective_id.in_(obj_ids), ObjectiveTask.is_deleted == False, Task.is_deleted == False)
        )).all()
        for (oid,) in link_rows:
            task_counts[oid] = task_counts.get(oid, 0) + 1

    # codes come from the stored numbers; the next free number under an objective is its counter
    code_map: Dict[int, str] = {o.id: cos_codes.objective_code(o, objs_by_id) for o in objs}
    next_task_code_map: Dict[int, str] = {o.id: f"{code_map[o.id]}.{o.next_child_seq or 1}" for o in objs}
    ordered_objs: List[DepartmentObjective] = []
    for d in depts:
        d_objs = [o for o in objs if o.department_id == d.id]
        for r in sorted([o for o in d_objs if o.parent_id is None], key=lambda x: (x.seq or 0, x.id)):
            ordered_objs.append(r)
            ordered_objs.extend(sorted([o for o in d_objs if o.parent_id == r.id], key=lambda x: (x.seq or 0, x.id)))
    dept_codes = {d.id: dept_short_code(d) for d in depts}

    return success_response(data={
        "quarter": quarter_info(fy, q),
        "objectives": [{
            "id": o.id,
            "code": code_map.get(o.id, ""),
            "full_code": cos_codes.full(dept_codes.get(o.department_id), code_map.get(o.id, "")),
            "next_task_code": next_task_code_map.get(o.id, ""),
            "next_full_code": cos_codes.full(dept_codes.get(o.department_id), next_task_code_map.get(o.id, "")),
            "priority": o.priority,
            "deadline": o.deadline or (objs_by_id[o.parent_id].deadline if o.parent_id and o.parent_id in objs_by_id else None),
            "tasks_count": task_counts.get(o.id, 0),
            "title": o.title,
            "level": "sub_objective" if o.parent_id else "objective",
            "parent_id": o.parent_id,
            "parent_title": titles.get(o.parent_id) if o.parent_id else None,
            "project_id": o.project_id if o.project_id is not None else (objs_by_id[o.parent_id].project_id if o.parent_id and o.parent_id in objs_by_id else None),
            "project_name": (
                o.project.name if getattr(o, "project", None)
                else (objs_by_id[o.parent_id].project.name if o.parent_id and o.parent_id in objs_by_id and getattr(objs_by_id[o.parent_id], "project", None) else None)
            ),
            "department": {
                "id": o.department_id,
                "name": dept_map[o.department_id].name if o.department_id in dept_map else None,
                "short_code": dept_short_code(dept_map[o.department_id]) if o.department_id in dept_map else None,
            },
            "task_quarter_id": tq,
        } for o in ordered_objs],
    }, message="Objectives fetched")


@router.get("/task-links", response_model=APIResponse)
async def task_links(
    task_ids: str = Query(..., max_length=4000),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Which objective each of these tasks belongs to (only objectives the caller may see),
    including subtasks that inherit the objective link from an ancestor task and their hierarchical code."""
    try:
        ids = [int(x) for x in task_ids.split(",") if x.strip()][:500]
    except ValueError:
        raise HTTPException(status_code=400, detail="task_ids must be a comma-separated list of numbers.")
    if not ids:
        return success_response(data={}, message="No tasks")

    # Each task, its parent, grandparent ... (up to 6 hops), and which of them are linked to an objective
    parent_of: Dict[int, Optional[int]] = {}
    link_of: Dict[int, tuple] = {}  # task id -> (objective, link number)
    frontier = list(ids)
    for _ in range(6):
        frontier = [t for t in frontier if t not in parent_of]
        if not frontier:
            break
        for tid, pid in (await db.execute(select(Task.id, Task.parent_id).filter(Task.id.in_(frontier), Task.is_deleted == False))).all():
            parent_of[tid] = pid
        for tid, o, seq in (await db.execute(
            select(ObjectiveTask.task_id, DepartmentObjective, ObjectiveTask.seq)
            .join(DepartmentObjective, DepartmentObjective.id == ObjectiveTask.objective_id)
            .filter(ObjectiveTask.task_id.in_(frontier), ObjectiveTask.is_deleted == False, DepartmentObjective.is_deleted == False)
        )).all():
            link_of[tid] = (o, seq)
        frontier = [parent_of[t] for t in frontier if parent_of.get(t)]

    # tid -> (objective, link number, inherited?, [task ids from the linked ancestor down to tid])
    resolved: Dict[int, tuple] = {}
    for tid in ids:
        down, cur, anchor = [tid], tid, None
        for _ in range(7):
            if cur is None:
                break
            if cur in link_of:
                par = parent_of.get(cur)
                if par and par in link_of and link_of[par][0].id == link_of[cur][0].id:
                    cur = par  # linked to the same objective as its parent: the page shows it as a subtask of that parent
                    down.append(cur)
                    continue
                anchor = cur
                break
            cur = parent_of.get(cur)
            if cur:
                down.append(cur)
        if anchor is not None:
            resolved[tid] = (link_of[anchor][0], link_of[anchor][1], anchor != tid, list(reversed(down)))

    if not resolved:
        return success_response(data={}, message="Links fetched")

    dept_ids = {o.department_id for o, *_ in resolved.values()}
    depts = {d.id: d for d in (await db.execute(
        select(TargetDepartment).options(selectinload(TargetDepartment.members))
        .filter(TargetDepartment.id.in_(dept_ids or {0}), TargetDepartment.is_deleted == False)
    )).scalars().all()}

    # parents of sub-objectives (for the code and the inherited project), and the order of subtasks under each linked ancestor
    objs_here = {o.id: o for o, *_ in resolved.values()}
    parent_ids = {o.parent_id for o in objs_here.values() if o.parent_id}
    parents: Dict[int, DepartmentObjective] = {}
    if parent_ids:
        parents = {p.id: p for p in (await db.execute(
            select(DepartmentObjective).options(selectinload(DepartmentObjective.project)).filter(DepartmentObjective.id.in_(parent_ids))
        )).scalars().all()}
    own_projects = {o.id: o for o in (await db.execute(
        select(DepartmentObjective).options(selectinload(DepartmentObjective.project)).filter(DepartmentObjective.id.in_(list(objs_here)))
    )).scalars().all()}
    holders = {chain[i] for _, _, _, chain in resolved.values() for i in range(len(chain) - 1)}
    kids_of: Dict[int, List[int]] = {}
    if holders:
        for cid, pid in (await db.execute(
            select(Task.id, Task.parent_id).filter(Task.parent_id.in_(holders), Task.is_deleted == False).order_by(Task.id)
        )).all():
            kids_of.setdefault(pid, []).append(cid)

    out = {}
    for tid, (o, link_seq, inherited, chain) in resolved.items():
        d = depts.get(o.department_id)
        if not (d and can_see(current_user, d)):
            continue
        o_full = own_projects.get(o.id, o)
        par = parents.get(o.parent_id) if o.parent_id else None
        proj_id = o_full.project_id if o_full.project_id is not None else (par.project_id if par else o.project_id)
        proj = getattr(o_full, "project", None) or (getattr(par, "project", None) if par else None)
        dcode = dept_short_code(d)
        ocode = f"{par.seq}.{o.seq}" if par else str(o.seq)
        tcode = f"{ocode}.{link_seq}"
        for i in range(len(chain) - 1):
            sibs = kids_of.get(chain[i], [])
            child = chain[i + 1]
            tcode += f".{sibs.index(child) + 1 if child in sibs else len(sibs) + 1}"
        out[str(tid)] = {
            "objective_id": o.id,
            "objective_code": ocode,
            "objective_full_code": cos_codes.full(dcode, ocode),
            "task_code": tcode,
            "project_code": cos_codes.full(dcode, tcode),
            "full_code": cos_codes.full(dcode, tcode),
            "is_subtask_inherited": inherited,
            "title": o.title,
            "description": o.description,
            "deadline": o.deadline or (par.deadline if par else None),
            "progress": float(o.progress or 0.0),
            "level": "sub_objective" if o.parent_id else "objective",
            "priority": o.priority,
            "project_id": proj_id,
            "project_name": proj.name if proj else None,
            "department": {"id": d.id, "name": d.name, "short_code": dcode},
            "quarter": quarter_info(o.fiscal_year, o.quarter_number)["label"],
        }
    return success_response(data=out, message="Links fetched")


async def _task_or_404(db: AsyncSession, task_id: int):
    row = (await db.execute(
        select(Task.id, Task.assigned_to_id, Task.assigned_by_id, Task.project_id, Task.deadline).filter(Task.id == task_id, Task.is_deleted == False)
    )).first()
    if not row:
        raise HTTPException(status_code=404, detail="Task not found.")
    return row


@router.post("/objectives/{obj_id}/tasks", response_model=APIResponse)
async def link_task(
    obj_id: int,
    link_in: TaskLink,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Attach a Task Center task to an objective. A task belongs to one objective, so linking again moves it.
    Allowed for people in the department, objective owners, or the task's assignee/creator; HOD and Director for any task."""
    o = await get_objective(db, obj_id)
    dept = await get_department(db, o.department_id)
    if not can_see(current_user, dept) and o.owner_id not in (None, current_user.id):
        raise HTTPException(status_code=403, detail="You are not part of this department.")
    task = await _task_or_404(db, link_in.task_id)
    if not (can_plan(current_user, dept) or current_user.id in (task.assigned_to_id, task.assigned_by_id)):
        raise HTTPException(status_code=403, detail="You can only link tasks you created or that are assigned to you.")
    # a task linked to a Q3 objective is a Q3 task in the Task Center too (only quarter_id is touched)
    tq = await task_quarter_id(db, o.fiscal_year, o.quarter_number, create=True)
    parent_obj = await get_objective(db, o.parent_id) if o.parent_id else None
    obj_project_id = o.project_id if o.project_id is not None else (parent_obj.project_id if parent_obj else None)
    obj_deadline = o.deadline or (parent_obj.deadline if parent_obj else None)
    eff_prio = o.priority if o.priority in PRIORITY_RANK else (parent_obj.priority if (parent_obj and parent_obj.priority in PRIORITY_RANK) else None)
    update_vals: Dict[str, Any] = {}
    if tq:
        update_vals["quarter_id"] = tq
    if obj_project_id and task.project_id is None:
        update_vals["project_id"] = obj_project_id
    if obj_deadline and not task.deadline:
        update_vals["deadline"] = obj_deadline
        update_vals["original_deadline"] = obj_deadline
    if eff_prio and not getattr(task, "ceo_priority", None):
        update_vals["ceo_priority"] = eff_prio
        update_vals["ceo_priority_set_at"] = o.priority_set_at or (parent_obj.priority_set_at if parent_obj else None) or datetime.utcnow()
        update_vals["ceo_priority_set_by_id"] = o.priority_set_by_id or (parent_obj.priority_set_by_id if parent_obj else None)
    if update_vals:
        await db.execute(sa_update(Task).where(Task.id == link_in.task_id).values(**update_vals))
    existing = (await db.execute(select(ObjectiveTask).filter(ObjectiveTask.task_id == link_in.task_id))).scalars().first()
    if existing and not existing.is_deleted and existing.objective_id == o.id:
        pass  # already there: keep its number
    elif existing:
        # moved, or linked again after an unlink: it is a new item under this objective, so it gets a new number
        existing.objective_id = o.id
        existing.is_deleted = False
        existing.linked_by_id = current_user.id
        existing.seq = await cos_codes.next_child_seq(db, o.id)
    else:
        db.add(ObjectiveTask(objective_id=o.id, task_id=link_in.task_id, linked_by_id=current_user.id, seq=await cos_codes.next_child_seq(db, o.id)))
    await db.commit()
    await publish_live_event("task_updated", {"task_id": link_in.task_id, "actor_id": current_user.id})
    info = await cos_codes.task_code_info(db, link_in.task_id)
    return success_response(data={
        "objective_id": o.id, "task_id": link_in.task_id,
        "ceo_priority": update_vals.get("ceo_priority") or getattr(task, "ceo_priority", None),
        "code": info["path"] if info else None, "full_code": info["full_code"] if info else None,
    }, message="Task linked")


@router.delete("/tasks/{task_id}/link", response_model=APIResponse)
async def unlink_task(
    task_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    link = (await db.execute(select(ObjectiveTask).filter(ObjectiveTask.task_id == task_id, ObjectiveTask.is_deleted == False))).scalars().first()
    if not link:
        return success_response(message="Task was not linked")
    o = await get_objective(db, link.objective_id)
    dept = await get_department(db, o.department_id)
    task = await _task_or_404(db, task_id)
    if not (can_plan(current_user, dept) or current_user.id in (task.assigned_to_id, task.assigned_by_id, link.linked_by_id)):
        raise HTTPException(status_code=403, detail="Only the HOD, the Director or the task's owner can unlink it.")
    link.is_deleted = True
    await db.commit()
    return success_response(message="Task unlinked")


@router.post("/task-quarters/current", response_model=APIResponse)
async def ensure_current_task_quarter(db: AsyncSession = Depends(deps.get_db), current_user: User = Depends(deps.get_current_user)) -> Any:
    """Called when the Task Center opens: makes sure it has a tab for the quarter we are in."""
    fy, q = current_quarter()
    before = await task_quarter_id(db, fy, q)
    qid = before or await task_quarter_id(db, fy, q, create=True)
    if not before:
        await db.commit()
    return success_response(data={"id": qid, "created": not before, "label": quarter_info(fy, q)["label"]}, message="Quarter ready")


# ----------------------------------------------------------------- Task Center "Objectives" tab

@router.get("/board", response_model=APIResponse)
async def objectives_board(
    fiscal_year: Optional[int] = Query(None),
    quarter: Optional[int] = Query(None),
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Every department the caller can see, each with its objectives and their tasks (sub-objectives)
    for one quarter. Read-only view of the same data the Departments page uses."""
    fy, q = (fiscal_year, quarter) if fiscal_year and quarter else current_quarter()
    check_quarter(fy, q)
    today = date.today().isoformat()
    depts = (await db.execute(
        select(TargetDepartment)
        .options(selectinload(TargetDepartment.hod), selectinload(TargetDepartment.members))
        .filter(TargetDepartment.is_deleted == False)
        .order_by(TargetDepartment.name)
    )).scalars().all()
    ids = [d.id for d in depts]
    objs = await objectives_for(db, ids, fy, q)
    linked = await tasks_for(db, [o.id for o in objs])
    targets = {
        t.department_id: t
        for t in (await db.execute(select(DepartmentQuarterTarget).filter(
            DepartmentQuarterTarget.department_id.in_(ids or [0]),
            DepartmentQuarterTarget.fiscal_year == fy,
            DepartmentQuarterTarget.quarter_number == q,
            DepartmentQuarterTarget.is_deleted == False,
        ))).scalars().all()
    }
    out = []
    for d in depts:
        if not can_see(current_user, d):
            continue
        planner = can_plan(current_user, d)
        tree = build_tree(
            [o for o in objs if o.department_id == d.id],
            today,
            tasks=linked,
            dept_codes={d.id: dept_short_code(d)},
            can_plan_dept=planner,
            user_id=current_user.id,
        )
        t = targets.get(d.id)
        out.append({
            **dept_payload(d),
            "message": t.message if t else None,
            **summarize(tree),
            "objectives_tree": tree,
            "can_plan": planner,
        })
    return success_response(data={
        "quarter": quarter_info(fy, q),
        "departments": out,
        "me": current_user.id,
        "is_director": is_director(current_user),
    }, message="Objectives board fetched")
