from typing import Any
from sqlalchemy import or_
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.api import deps
from app.models.task import Task, TaskStatusEnum
from app.models.user import User
from app.models.notification import Notification, NotificationTypeEnum
from app.schemas.task import TaskCreate, TaskUpdate, Task as TaskSchema
from app.core.responses import APIResponse, success_response, error_response
from app.core.scheduling import find_next_free_date_and_slot, find_next_free_slot
from app.core.live_events import publish_live_event
from app.services.cos_access import cos_today, is_ceo, pushed_dates_for_tasks, record_task_push, valid_date
from app.services.knowledge_indexer import KnowledgeIndexer
from app.services.mentions import extract_mentioned_users

router = APIRouter()


async def _create_task_assignment_notification(
    db: AsyncSession, task: Task, assigned_by_user: User
):
    if not task.assigned_to_id or task.assigned_to_id == assigned_by_user.id:
        return
    assigner_name = assigned_by_user.full_name or assigned_by_user.username or "Someone"
    notif = Notification(
        title=f"Task assigned: {task.title}",
        message=f'{assigner_name} assigned you the task "{task.title}".',
        type=NotificationTypeEnum.task_assigned,
        user_id=task.assigned_to_id,
    )
    db.add(notif)

@router.get("", response_model=APIResponse)
async def read_tasks(
    db: AsyncSession = Depends(deps.get_db),
    skip: int = 0,
    limit: int = 100,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    stmt = (
        select(Task)
        .options(selectinload(Task.assigned_to), selectinload(Task.assigned_by), selectinload(Task.subtasks))
        .filter(Task.is_deleted == False)
        .order_by(Task.id.desc())
    )

    result = await db.execute(stmt.offset(skip).limit(limit))
    tasks = result.scalars().all()
    
    from datetime import timedelta
    today_d = cos_today()
    today_str = today_d.isoformat()
    rollover_d = today_d + timedelta(days=1) if today_d.weekday() == 6 else today_d
    rollover_str = rollover_d.isoformat()
    pushed_any = False
    for t in tasks:
        if t.assigned_to_id == current_user.id and str(t.status).split('.')[-1] not in ["completed", "done"]:
            date_to_check = t.scheduled_date
            if not date_to_check and t.deadline:
                date_to_check = t.deadline.split('T')[0] if isinstance(t.deadline, str) else t.deadline.strftime('%Y-%m-%d')
            if date_to_check and str(date_to_check)[:10] < today_str:
                # Roll over uncompleted past tasks to today as Flexible/Unscheduled (no fixed time slot)
                prev_date = str(date_to_check)[:10]
                t.scheduled_date = rollover_str
                t.scheduled_start_time = None
                t.scheduled_end_time = None
                t.pushed_to_next_day = True
                record_task_push(db, t.id, prev_date, rollover_str, current_user.id)
                pushed_any = True
    if pushed_any:
        await db.commit()
        
    pushed_map = await pushed_dates_for_tasks(db, tasks)
    data = []
    for t in tasks:
        d = TaskSchema.from_orm(t).dict()
        pinfo = pushed_map.get(t.id) or {}
        d["pushed_from_date"] = pinfo.get("from")
        d["pushed_to_date"] = pinfo.get("to")
        try:
            d["has_subtasks"] = len([s for s in t.subtasks if not s.is_deleted]) > 0
        except Exception:
            d["has_subtasks"] = False
        data.append(d)
    
    # Also fetch open/in-progress accepted issues scoped appropriately
    from app.models.issue import Issue, IssueAssignmentStatusEnum, IssueStatusEnum
    from app.models.deleted_user import DeletedUser
    deleted_orig_ids = select(DeletedUser.original_user_id)
    user_role = (current_user.role.value if hasattr(current_user.role, "value") else (current_user.role or "employee")).lower()
    is_admin = user_role in ("ceo", "admin", "super_admin") or current_user.id == 1 or getattr(current_user, "is_superuser", False)

    issues_stmt = (
        select(Issue)
        .options(selectinload(Issue.assigned_user), selectinload(Issue.reported_by))
        .filter(
            Issue.is_deleted == False,
            Issue.assignment_status == IssueAssignmentStatusEnum.accepted,
            Issue.status.notin_([IssueStatusEnum.resolved, IssueStatusEnum.closed]),
            ~Issue.reported_by.has((User.is_deleted == True) | (User.is_active == False)),
            ~Issue.assigned_user.has((User.is_deleted == True) | (User.is_active == False)),
            or_(Issue.reported_by_id == None, Issue.reported_by_id.notin_(deleted_orig_ids)),
            or_(Issue.assigned_user_id == None, Issue.assigned_user_id.notin_(deleted_orig_ids)),
        )
    )
    if not is_admin:
        issues_stmt = issues_stmt.filter(
            or_(
                Issue.reported_by_id == current_user.id,
                Issue.assigned_user_id == current_user.id,
            )
        )
        
    issues_result = await db.execute(issues_stmt.offset(skip).limit(limit))
    issues = issues_result.scalars().all()
    
    for issue in issues:
        mapped_status = "open"
        if issue.status:
            if issue.status in ["resolved", "closed"] or getattr(issue.status, "value", None) in ["resolved", "closed"]:
                mapped_status = "completed"
            else:
                mapped_status = issue.status.value if hasattr(issue.status, "value") else issue.status

        data.append({
            "id": issue.id,
            "title": f"[Issue] {issue.title}",
            "description": issue.description,
            "status": mapped_status,
            "priority": issue.priority.value if hasattr(issue.priority, "value") else issue.priority,
            "deadline": issue.deadline,
            "progress": 100.0 if mapped_status == "completed" else 0.0,
            "source": "issue",
            "assigned_to_id": issue.assigned_user_id,
            "assigned_by_id": issue.reported_by_id,
            "project_id": issue.project_id,
            "assigned_to": {
                "id": issue.assigned_user.id,
                "name": issue.assigned_user.full_name,
                "avatar": issue.assigned_user.profile_picture,
                "full_name": issue.assigned_user.full_name,
                "profile_picture": issue.assigned_user.profile_picture
            } if issue.assigned_user else None,
            "assigned_by": {
                "id": issue.reported_by.id,
                "name": issue.reported_by.full_name,
                "avatar": issue.reported_by.profile_picture,
                "full_name": issue.reported_by.full_name,
                "profile_picture": issue.reported_by.profile_picture
            } if issue.reported_by else None,
            "is_issue": True,
            "has_subtasks": False,
            "scheduled_date": issue.scheduled_date,
            "scheduled_start_time": getattr(issue, "scheduled_start_time", None),
            "scheduled_end_time": getattr(issue, "scheduled_end_time", None),
            "extended_time": getattr(issue, "extended_time", None),
            "pushed_to_next_day": getattr(issue, "pushed_to_next_day", False),
            "actual_completion_date": getattr(issue, "actual_completion_date", None) or (issue.updated_at.strftime('%Y-%m-%d') if mapped_status == "completed" and issue.updated_at else None)
        })
        
    return success_response(data=data, message="Tasks retrieved successfully")

@router.get("/overdue", response_model=APIResponse)
async def read_overdue_tasks(
    db: AsyncSession = Depends(deps.get_db),
    skip: int = 0,
    limit: int = 100,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    from datetime import datetime
    from sqlalchemy import or_
    today_str = datetime.now().strftime('%Y-%m-%d')
    stmt = (
        select(Task)
        .options(selectinload(Task.assigned_to), selectinload(Task.assigned_by))
        .filter(Task.is_deleted == False)
        .filter(Task.status != TaskStatusEnum.completed)
        .filter(
            or_(
                Task.deadline < today_str,
                Task.scheduled_date < today_str
            )
        )
        .order_by(Task.id.desc())
    )

    result = await db.execute(stmt.offset(skip).limit(limit))
    tasks = result.scalars().all()
    data = [TaskSchema.from_orm(t).dict() for t in tasks]
    return success_response(data=data, message="Overdue tasks retrieved successfully")

async def update_project_progress(db: AsyncSession, project_id: int):
    from app.models.project import Project
    
    # 1. Get all tasks for this project
    result = await db.execute(select(Task).filter(Task.project_id == project_id, Task.is_deleted == False))
    tasks = result.scalars().all()
    
    if not tasks:
        progress = 0.0
    else:
        completed_tasks = [t for t in tasks if t.status == "completed"]
        progress = (len(completed_tasks) / len(tasks)) * 100.0
        
    # 2. Get project and update progress
    proj_result = await db.execute(select(Project).filter(Project.id == project_id))
    project = proj_result.scalars().first()
    if project:
        project.progress = progress
        await db.commit()

@router.post("", response_model=APIResponse)
async def create_task(
    *,
    db: AsyncSession = Depends(deps.get_db),
    task_in: TaskCreate,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    try:
        task_data = task_in.dict(exclude_unset=True)
        
        idempotency_key = task_data.get("idempotency_key")
        if idempotency_key:
            existing_task_res = await db.execute(select(Task).filter(Task.idempotency_key == idempotency_key))
            existing_task = existing_task_res.scalars().first()
            if existing_task:
                return APIResponse(
                    status="success",
                    message="Task created successfully (idempotency)",
                    data=existing_task
                )
        
        # Determine quarter_id from deadline or scheduled_date
        date_str = task_data.get("deadline") or task_data.get("scheduled_date")
        if date_str:
            if hasattr(date_str, "strftime"):
                date_str = date_str.strftime("%Y-%m-%d")
            else:
                date_str = str(date_str)
        
        quarter_id = None
        if date_str:
            if 'T' in date_str:
                date_str = date_str.split('T')[0]
            from app.models.quarter import Quarter
            q_res = await db.execute(select(Quarter).filter(
                Quarter.is_deleted == False,
                Quarter.start_date <= date_str,
                Quarter.end_date >= date_str
            ))
            quarter = q_res.scalars().first()
            if quarter:
                quarter_id = quarter.id

        parent_id = task_data.get("parent_id")
        if parent_id:
            parent_r = await db.execute(select(Task).filter(Task.id == parent_id, Task.is_deleted == False))
            parent_task = parent_r.scalars().first()
            if parent_task:
                if not task_data.get("project_id") and parent_task.project_id:
                    task_data["project_id"] = parent_task.project_id
                if not quarter_id and parent_task.quarter_id:
                    quarter_id = parent_task.quarter_id
                
        if not task_data.get("assigned_to_id"):
            task_data["assigned_to_id"] = current_user.id
        if "ceo_priority" in task_data and task_data["ceo_priority"]:
            if not is_ceo(current_user):
                raise HTTPException(status_code=403, detail="Only the CEO can set priorities.")
            cp = str(task_data["ceo_priority"]).strip().upper()
            if cp not in ("P1", "P2", "P3"):
                raise HTTPException(status_code=400, detail="Priority must be P1, P2, or P3.")
            from datetime import datetime as _dt_cp
            task_data["ceo_priority"] = cp
            task_data["ceo_priority_set_at"] = _dt_cp.utcnow()
            task_data["ceo_priority_set_by_id"] = current_user.id
        if task_data.get("scheduled_date") == "":
            task_data["scheduled_date"] = None
        if task_data.get("scheduled_start_time") == "":
            task_data["scheduled_start_time"] = None
        if task_data.get("scheduled_end_time") == "":
            task_data["scheduled_end_time"] = None
        if not task_data.get("scheduled_start_time"):
            task_data["scheduled_start_time"] = None
            task_data["scheduled_end_time"] = None
        db_task = Task(**task_data, assigned_by_id=current_user.id, quarter_id=quarter_id)
        db.add(db_task)
        await db.flush()

        if db_task.assigned_to_id:
            await _create_task_assignment_notification(db, db_task, current_user)
        if db_task.description:
            mentioned = await extract_mentioned_users(db, db_task.description)
            for mu in mentioned:
                if mu.id != current_user.id:
                    db.add(Notification(
                        title=f"Tagged in task by {current_user.full_name or 'a teammate'}",
                        message=f"{current_user.full_name or 'A teammate'} tagged you in task '{db_task.title}': {db_task.description[:120]}",
                        type=NotificationTypeEnum.project_update,
                        user_id=mu.id,
                        link=f"/workcenter?task={db_task.id}&tab=updates&focus=reply",
                    ))

        await db.commit()

        try:
            indexer = KnowledgeIndexer(db)
            await indexer.index_task(db_task.id)
            await db.commit()
        except Exception:
            pass

        await db.refresh(db_task)
        
        # Recalculate project progress
        if db_task.project_id:
            await update_project_progress(db, db_task.project_id)
        if db_task.parent_id:
            try:
                from app.api.v1.endpoints.workcenter import _recalculate_parent_progress
                await _recalculate_parent_progress(db, db_task.parent_id)
            except Exception:
                pass
            
        # Reload with relationships
        res = await db.execute(select(Task).options(selectinload(Task.assigned_to), selectinload(Task.assigned_by)).filter(Task.id == db_task.id))
        db_task_loaded = res.scalars().first()
        await publish_live_event("task_updated", {"task_id": db_task.id, "actor_id": current_user.id})

        return success_response(
            data=TaskSchema.from_orm(db_task_loaded).dict(),
            message="Task created successfully"
        )
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content={"message": str(e), "traceback": error_details})

@router.get("/{id}", response_model=APIResponse)
async def get_task(
    *,
    db: AsyncSession = Depends(deps.get_db),
    id: int,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    result = await db.execute(
        select(Task)
        .options(selectinload(Task.assigned_to), selectinload(Task.assigned_by), selectinload(Task.project))
        .filter(Task.id == id, Task.is_deleted == False)
    )
    task = result.scalars().first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return success_response(data=TaskSchema.from_orm(task).dict(), message="Task fetched successfully")

@router.put("/{id}", response_model=APIResponse)
async def update_task(
    *,
    db: AsyncSession = Depends(deps.get_db),
    id: int,
    task_in: TaskUpdate,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    result = await db.execute(select(Task).options(selectinload(Task.assigned_to), selectinload(Task.assigned_by)).filter(Task.id == id, Task.is_deleted == False))
    task = result.scalars().first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
        
    old_project_id = task.project_id
    old_assigned_to_id = task.assigned_to_id
    prev_push_from = valid_date(task.scheduled_date) or valid_date(task.deadline)
    update_data = task_in.dict(exclude_unset=True)

    if "ceo_priority" in update_data:
        if not is_ceo(current_user):
            raise HTTPException(status_code=403, detail="Only the CEO can set priorities.")
        old_cp = task.ceo_priority
        raw_cp = update_data["ceo_priority"]
        cp = str(raw_cp).strip().upper() if raw_cp and str(raw_cp).strip() else None
        if cp and cp not in ("P1", "P2", "P3"):
            raise HTTPException(status_code=400, detail="Priority must be P1, P2, or P3.")
        from datetime import datetime as _dt_cp
        rank = {"P1": 1, "P2": 2, "P3": 3}
        update_data["ceo_priority"] = cp
        if cp != old_cp:
            task.ceo_priority_set_at = _dt_cp.utcnow() if cp else None
            task.ceo_priority_set_by_id = current_user.id if cp else None
            raised = bool(cp) and (old_cp is None or rank[cp] < rank.get(old_cp, 99))
            target_uid = update_data.get("assigned_to_id") or task.assigned_to_id
            if raised and target_uid and target_uid != current_user.id:
                who = current_user.full_name or current_user.email
                db.add(Notification(
                    title=f"{cp} priority: {task.title}",
                    message=f'{who} marked "{task.title}" as {cp} priority.',
                    type=NotificationTypeEnum.priority,
                    user_id=target_uid,
                    link=f"/workcenter?task={task.id}",
                ))
    for _blank_field in ("deadline", "scheduled_date", "scheduled_start_time", "scheduled_end_time"):
        if _blank_field in update_data and update_data[_blank_field] == "":
            update_data[_blank_field] = None
    
    # Normalize actual_completion_date to YYYY-MM-DD string (column is VARCHAR)
    if "actual_completion_date" in update_data:
        raw_acd = update_data["actual_completion_date"]
        if hasattr(raw_acd, "strftime"):
            update_data["actual_completion_date"] = raw_acd.strftime("%Y-%m-%d")
        elif isinstance(raw_acd, str):
            update_data["actual_completion_date"] = valid_date(raw_acd) if raw_acd.strip() else None

    for field, value in update_data.items():
        setattr(task, field, value)
        
    if update_data.get("pushed_to_next_day"):
        new_push_to = valid_date(task.scheduled_date) or valid_date(task.deadline)
        record_task_push(db, task.id, prev_push_from, new_push_to, current_user.id)
    elif (update_data.get("scheduled_date") or update_data.get("scheduled_start_time")) and getattr(task, "pushed_to_next_day", False):
        # Planned by hand → no longer an auto-pushed leftover; show it on the calendar again.
        task.pushed_to_next_day = False
        
    if update_data.get("status") in [TaskStatusEnum.completed, "completed", "done"]:
        if not valid_date(task.actual_completion_date):
            task.actual_completion_date = cos_today().isoformat()
    elif update_data.get("status") and update_data.get("status") not in [TaskStatusEnum.completed, "completed", "done"]:
        task.actual_completion_date = None

    if update_data.get("status"):
        try:
            status_val = str(update_data.get("status")).split('.')[-1]
            is_issue_task = (task.source and (task.source == "issue" or task.source.startswith("issue:"))) or (task.title and task.title.startswith("[Issue]"))
            if is_issue_task:
                issue_id = None
                if task.source and task.source.startswith("issue:"):
                    try:
                        issue_id = int(task.source.split(":")[1])
                    except (ValueError, IndexError):
                        pass
                from app.models.issue import Issue, IssueStatusEnum
                clean_title = task.title.replace("[Issue]", "").strip()
                issue_stmt = select(Issue).filter(Issue.is_deleted == False)
                if issue_id:
                    issue_stmt = issue_stmt.filter(Issue.id == issue_id)
                else:
                    issue_stmt = issue_stmt.filter(or_(Issue.title == clean_title, Issue.title.ilike(clean_title)))
                issue_res = await db.execute(issue_stmt)
                matched_issue = issue_res.scalars().first()
                if matched_issue:
                    task.source = f"issue:{matched_issue.id}"
                    is_completed = status_val in ["completed", "done", "resolved", "closed"]
                    new_issue_status = IssueStatusEnum.resolved if is_completed else IssueStatusEnum.in_progress
                    matched_issue.status = new_issue_status
                    if is_completed and not matched_issue.actual_completion_date:
                        matched_issue.actual_completion_date = datetime.utcnow().strftime('%Y-%m-%d')
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Failed to sync task update to issue: {e}")

    # Determine quarter_id from updated deadline or scheduled_date
    date_str = update_data.get("deadline") or update_data.get("scheduled_date")
    if date_str:
        if hasattr(date_str, "strftime"):
            date_str = date_str.strftime("%Y-%m-%d")
        else:
            date_str = str(date_str)
            
        if 'T' in date_str:
            date_str = date_str.split('T')[0]
        from app.models.quarter import Quarter
        q_res = await db.execute(select(Quarter).filter(
            Quarter.is_deleted == False,
            Quarter.start_date <= date_str,
            Quarter.end_date >= date_str
        ))
        quarter = q_res.scalars().first()
        if quarter:
            task.quarter_id = quarter.id
        
    if task.assigned_to_id and task.assigned_to_id != old_assigned_to_id:
        await _create_task_assignment_notification(db, task, current_user)
        # Add task history record for legacy update
        try:
            from app.models.task_history import TaskHistory
            db.add(TaskHistory(
                task_id=task.id,
                action="assigned",
                description="Reassigned",
                old_value=str(old_assigned_to_id),
                new_value=str(task.assigned_to_id),
                performed_by_id=current_user.id
            ))
        except Exception:
            pass

    if str(update_data.get("status")).split('.')[-1] in ["completed", "done"] and update_data.get("extended_time"):
        extended_hours = float(update_data["extended_time"])
        if extended_hours > 0 and task.scheduled_date and task.scheduled_start_time:
            try:
                subsequent_res = await db.execute(
                    select(Task).filter(
                        Task.assigned_to_id == task.assigned_to_id,
                        Task.scheduled_date == task.scheduled_date,
                        Task.scheduled_start_time > task.scheduled_start_time,
                        Task.is_deleted == False,
                        Task.id != task.id,
                        Task.status != 'completed'
                    ).order_by(Task.scheduled_start_time)
                )
                subsequent_tasks = subsequent_res.scalars().all()
                for st_task in subsequent_tasks:
                    if st_task.scheduled_start_time:
                        parts = st_task.scheduled_start_time.split(':')
                        h, m = int(parts[0]), int(parts[1])
                        new_h = h + int(extended_hours)
                        if new_h >= 24:
                            new_h -= 24
                            from datetime import datetime, timedelta
                            prev_st_date = valid_date(st_task.scheduled_date) or valid_date(st_task.deadline)
                            d = datetime.strptime(st_task.scheduled_date, "%Y-%m-%d")
                            d += timedelta(days=1)
                            if d.weekday() == 6:
                                d += timedelta(days=1)
                            new_st_date = d.strftime("%Y-%m-%d")
                            st_task.scheduled_date = new_st_date
                            st_task.pushed_to_next_day = True
                            record_task_push(db, st_task.id, prev_st_date, new_st_date, current_user.id)
                        st_task.scheduled_start_time = f"{new_h:02d}:{m:02d}"
                    if st_task.scheduled_end_time:
                        parts = st_task.scheduled_end_time.split(':')
                        h, m = int(parts[0]), int(parts[1])
                        new_h = h + int(extended_hours)
                        if new_h >= 24:
                            new_h -= 24
                        st_task.scheduled_end_time = f"{new_h:02d}:{m:02d}"
            except Exception as e:
                print("Error cascading task", e)

    if "description" in update_data and update_data["description"]:
        mentioned = await extract_mentioned_users(db, str(update_data["description"]))
        for mu in mentioned:
            if mu.id != current_user.id:
                db.add(Notification(
                    title="Tagged in task description",
                    message=f"{current_user.full_name or 'A teammate'} tagged you in task '{task.title}': {str(update_data['description'])[:120]}",
                    type=NotificationTypeEnum.project_update,
                    user_id=mu.id,
                    link=f"/workcenter?task={task.id}&tab=updates&focus=reply",
                ))

    await db.commit()

    try:
        indexer = KnowledgeIndexer(db)
        await indexer.index_task(task.id)
        await db.commit()
    except Exception:
        pass
    
    # Recalculate progress for new and old projects
    if task.project_id:
        await update_project_progress(db, task.project_id)
    if old_project_id and old_project_id != task.project_id:
        await update_project_progress(db, old_project_id)
        
    # Reload with relationships to avoid lazy loading issues in serialization
    res = await db.execute(select(Task).options(selectinload(Task.assigned_to), selectinload(Task.assigned_by)).filter(Task.id == id))
    task_loaded = res.scalars().first()
    pushed_map = await pushed_dates_for_tasks(db, [task_loaded] if task_loaded else [])
    await publish_live_event("task_updated", {"task_id": task.id, "actor_id": current_user.id})

    d = TaskSchema.from_orm(task_loaded).dict()
    pinfo = pushed_map.get(task_loaded.id) or {}
    d["pushed_from_date"] = pinfo.get("from")
    d["pushed_to_date"] = pinfo.get("to")
    return success_response(data=d, message="Task updated")

@router.delete("/{id}", response_model=APIResponse)
async def delete_task(
    *,
    db: AsyncSession = Depends(deps.get_db),
    id: int,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    result = await db.execute(select(Task).filter(Task.id == id))
    task = result.scalars().first()
    if not task:
        return error_response(message="Task not found")
        
    project_id = task.project_id
    task.is_deleted = True
    await db.commit()
    
    # Recalculate project progress
    if project_id:
        await update_project_progress(db, project_id)
        
    return success_response(message="Task deleted")
