from typing import Any, Optional
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.api import deps
from app.models.user import User, RoleEnum
from app.models.deleted_user import DeletedUser
from app.models.department import Department
from app.models.role import Role
from app.schemas.user import (
    UserCreate, 
    UserUpdate, 
    DepartmentCreate, 
    RoleCreate
)
from app.core.security import get_password_hash
from app.core.responses import APIResponse, success_response, error_response

router = APIRouter()

# ----------------- User Management Endpoints -----------------

@router.get("", response_model=APIResponse)
async def read_users(
    db: AsyncSession = Depends(deps.get_db),
    role: Optional[str] = None,
    department: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    query = select(User).filter(User.is_deleted == False)
    if role:
        query = query.filter(User.role == role)
    if department:
        query = query.filter(User.department == department)
    
    result = await db.execute(query.offset(skip).limit(limit))
    users = result.scalars().all()
    
    # Serialize with all employee details
    data = [
        {
            "id": u.id, 
            "email": u.email, 
            "username": u.username,
            "full_name": u.full_name, 
            "role": u.role, 
            "department": u.department,
            "phone": u.phone,
            "github": u.github,
            "linkedin": u.linkedin,
            "profile_picture": u.profile_picture,
            "is_active": u.is_active
        } 
        for u in users
    ]
    return success_response(data=data, message="Users fetched successfully")

@router.post("", response_model=APIResponse)
async def create_user(
    *,
    db: AsyncSession = Depends(deps.get_db),
    user_in: UserCreate,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    # Check if user exists
    result = await db.execute(select(User).filter(User.email == user_in.email))
    if result.scalars().first():
        raise HTTPException(
            status_code=400,
            detail="The user with this email already exists in the system.",
        )
        
    result_username = await db.execute(select(User).filter(User.username == user_in.username))
    if result_username.scalars().first():
        raise HTTPException(
            status_code=400,
            detail="The user with this username already exists in the system.",
        )
        
    
    user_data = user_in.dict(exclude={"password"})
    
    # Map frontend custom roles to database enum
    valid_roles = ["super_admin", "admin", "ceo", "manager", "team_lead", "employee"]
    if user_data.get("role") and user_data["role"].lower() not in valid_roles:
        user_data["role"] = "employee"
    elif user_data.get("role"):
        user_data["role"] = user_data["role"].lower()
        
    hashed_password = get_password_hash(user_in.password)
    
    db_user = User(**user_data, hashed_password=hashed_password)
    db.add(db_user)
    await db.commit()
    await db.refresh(db_user)
    
    return success_response(
        data={"id": db_user.id, "email": db_user.email, "role": db_user.role, "department": db_user.department},
        message="User created successfully"
    )

@router.put("/{user_id}", response_model=APIResponse)
async def update_user(
    user_id: int,
    *,
    db: AsyncSession = Depends(deps.get_db),
    user_in: UserUpdate,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if (current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1) and current_user.id != user_id:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO or the user themselves."
        )
    result = await db.execute(select(User).filter(User.id == user_id, User.is_deleted == False))
    db_user = result.scalars().first()
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")
        
    update_data = user_in.dict(exclude_unset=True)
    
    # Non-CEO users cannot modify administrative fields like role, department, or active status
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        update_data.pop("role", None)
        update_data.pop("department", None)
        update_data.pop("is_active", None)
        
    # Safeguard: Only User ID 1 (Vincent) can have role CEO
    if update_data.get("role") in ("ceo", "CEO") and user_id != 1:
        update_data["role"] = "employee" 
        
    if "password" in update_data and update_data["password"]:
        hashed_password = get_password_hash(update_data["password"])
        db_user.hashed_password = hashed_password
        del update_data["password"]
        
    # Map frontend custom roles to database enum
    valid_roles = ["super_admin", "admin", "ceo", "manager", "team_lead", "employee"]
    if "role" in update_data and update_data["role"]:
        if update_data["role"].lower() not in valid_roles:
            update_data["role"] = "employee"
        else:
            update_data["role"] = update_data["role"].lower()

    for field, val in update_data.items():
        setattr(db_user, field, val)
        
    db.add(db_user)
    await db.commit()
    await db.refresh(db_user)
    
    return success_response(
        data={"id": db_user.id, "email": db_user.email, "role": db_user.role, "is_active": db_user.is_active},
        message="User updated successfully"
    )

@router.delete("/{user_id}", response_model=APIResponse)
async def delete_user(
    user_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    result = await db.execute(select(User).filter(User.id == user_id, User.is_deleted == False))
    db_user = result.scalars().first()
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    # Move the user record into deleted_user table
    archived = DeletedUser(
        original_user_id = db_user.id,
        full_name        = db_user.full_name,
        username         = db_user.username,
        email            = db_user.email,
        hashed_password  = db_user.hashed_password,
        role             = db_user.role,
        department       = db_user.department,
        github           = db_user.github,
        linkedin         = db_user.linkedin,
        phone            = db_user.phone,
        profile_picture  = db_user.profile_picture,
        is_active        = db_user.is_active,
        created_at       = db_user.created_at,
        updated_at       = db_user.updated_at,
        deleted_at       = datetime.utcnow()
    )
    db.add(archived)

    # Soft-delete from the main user table
    db_user.is_deleted = True
    db.add(db_user)
    await db.commit()
    return success_response(message="User archived and removed successfully")


@router.get("/deleted", response_model=APIResponse)
async def get_deleted_users(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    """Return all previously deleted (archived) employees from the deleted_user table."""
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    result = await db.execute(select(DeletedUser).order_by(DeletedUser.deleted_at.desc()))
    deleted_users = result.scalars().all()

    data = [
        {
            "id":               u.id,
            "original_user_id": u.original_user_id,
            "full_name":        u.full_name,
            "username":         u.username,
            "email":            u.email,
            "role":             u.role,
            "department":       u.department,
            "github":           u.github,
            "linkedin":         u.linkedin,
            "phone":            u.phone,
            "profile_picture":  u.profile_picture,
            "is_active":        u.is_active,
            "created_at":       u.created_at.isoformat() if u.created_at else None,
            "deleted_at":       u.deleted_at.isoformat() if u.deleted_at else None,
        }
        for u in deleted_users
    ]
    return success_response(data=data, message="Deleted users fetched successfully")


# ----------------- Departments & Roles Endpoints -----------------

@router.get("/departments", response_model=APIResponse)
async def list_departments_and_roles(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    result = await db.execute(
        select(Department).options(selectinload(Department.roles)).filter(Department.is_deleted == False)
    )
    departments = result.scalars().all()
    
    data = []
    for dept in departments:
        roles_data = []
        for role in dept.roles:
            if not role.is_deleted:
                roles_data.append({
                    "id": role.id,
                    "name": role.name,
                    "is_custom": role.is_custom,
                    "permissions": role.permissions or []
                })
        data.append({
            "id": dept.id,
            "name": dept.name,
            "is_custom": dept.is_custom,
            "roles": roles_data
        })
        
    return success_response(data=data, message="Departments and roles fetched successfully")

@router.post("/departments", response_model=APIResponse)
async def create_department(
    *,
    db: AsyncSession = Depends(deps.get_db),
    dept_in: DepartmentCreate,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    # Check if department exists
    result = await db.execute(select(Department).filter(Department.name == dept_in.name, Department.is_deleted == False))
    if result.scalars().first():
        raise HTTPException(status_code=400, detail="Department already exists")
        
    db_dept = Department(name=dept_in.name, is_custom=True)
    db.add(db_dept)
    await db.commit()
    await db.refresh(db_dept)
    
    return success_response(
        data={"id": db_dept.id, "name": db_dept.name, "is_custom": db_dept.is_custom},
        message="Department created successfully"
    )

@router.post("/departments/{dept_id}/roles", response_model=APIResponse)
async def create_role_under_department(
    dept_id: int,
    *,
    db: AsyncSession = Depends(deps.get_db),
    role_in: RoleCreate,
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    # Check if department exists
    result = await db.execute(select(Department).filter(Department.id == dept_id, Department.is_deleted == False))
    dept = result.scalars().first()
    if not dept:
        raise HTTPException(status_code=404, detail="Department not found")
        
    # Check if role exists in this department
    role_res = await db.execute(
        select(Role).filter(Role.name == role_in.name, Role.department_id == dept_id, Role.is_deleted == False)
    )
    if role_res.scalars().first():
        raise HTTPException(status_code=400, detail="Role already exists in this department")
        
    db_role = Role(
        name=role_in.name,
        permissions=role_in.permissions,
        is_custom=True,
        department_id=dept_id
    )
    db.add(db_role)
    await db.commit()
    await db.refresh(db_role)
    
    return success_response(
        data={
            "id": db_role.id,
            "name": db_role.name,
            "is_custom": db_role.is_custom,
            "permissions": db_role.permissions,
            "department_id": db_role.department_id
        },
        message="Role created successfully"
    )

@router.put("/departments/{dept_id}/roles/{role_id}", response_model=APIResponse)
async def update_role_permissions(
    dept_id: int,
    role_id: int,
    *,
    db: AsyncSession = Depends(deps.get_db),
    permissions: list[str],
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    result = await db.execute(
        select(Role).filter(Role.id == role_id, Role.department_id == dept_id, Role.is_deleted == False)
    )
    role = result.scalars().first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found or doesn't belong to this department")
        
    role.permissions = permissions
    db.add(role)
    await db.commit()
    await db.refresh(role)
    
    return success_response(
        data={
            "id": role.id,
            "name": role.name,
            "permissions": role.permissions,
            "department_id": role.department_id
        },
        message="Role permissions updated successfully"
    )

@router.delete("/departments/{dept_id}", response_model=APIResponse)
async def delete_department(
    dept_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    result = await db.execute(select(Department).filter(Department.id == dept_id, Department.is_deleted == False))
    dept = result.scalars().first()
    if not dept:
        raise HTTPException(status_code=404, detail="Department not found")
        
    dept.is_deleted = True
    db.add(dept)
    
    # Soft delete all roles under this department
    roles_res = await db.execute(select(Role).filter(Role.department_id == dept_id, Role.is_deleted == False))
    for r in roles_res.scalars().all():
        r.is_deleted = True
        db.add(r)
        
    await db.commit()
    return success_response(message="Department and all its roles soft-deleted successfully")

@router.delete("/departments/{dept_id}/roles/{role_id}", response_model=APIResponse)
async def delete_role(
    dept_id: int,
    role_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    if current_user.role != "CEO" and current_user.role != "ceo" and current_user.id != 1:
        raise HTTPException(
            status_code=403,
            detail="Operation restricted to the CEO only."
        )
    result = await db.execute(
        select(Role).filter(Role.id == role_id, Role.department_id == dept_id, Role.is_deleted == False)
    )
    role = result.scalars().first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found or doesn't belong to this department")
        
    role.is_deleted = True
    db.add(role)
    await db.commit()
    return success_response(message="Role soft-deleted successfully")


from app.models.meeting import Meeting, MeetingParticipant, ParticipantStatusEnum
from app.models.task import Task
from sqlalchemy import or_, and_

@router.get("/{user_id}/availability", response_model=APIResponse)
async def check_availability(
    user_id: int,
    date: str,
    start_time: str,
    end_time: str,
    exclude_task_id: Optional[int] = None,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    from app.models.meeting import MeetingStatusEnum
    from app.models.task import TaskStatusEnum
    from app.core.scheduling import _add_one_hour, _normalize_hhmm, format_conflict, is_overlapping
    from sqlalchemy import or_, and_

    day_str = str(date)[:10]
    req_s = _normalize_hhmm(start_time) or start_time[:5]
    req_e = _normalize_hhmm(end_time) or end_time[:5]

    def _slot_range(raw_s: Optional[str], raw_e: Optional[str]) -> Optional[tuple[str, str]]:
        s = _normalize_hhmm(raw_s)
        if not s:
            return None
        e = _normalize_hhmm(raw_e) or _add_one_hour(s)
        return (s, e)

    # 1. Check all non-cancelled/non-completed Meetings on day_str where user is host OR non-declined participant
    meetings_res = await db.execute(
        select(Meeting)
        .options(selectinload(Meeting.participant_entries))
        .filter(
            Meeting.date == day_str,
            Meeting.is_deleted == False,
            Meeting.status.notin_([MeetingStatusEnum.cancelled, MeetingStatusEnum.completed]),
            Meeting.start_time.isnot(None),
            Meeting.start_time != '',
        )
    )
    day_user_meetings = []
    conflicting_meetings = []
    for m in meetings_res.scalars().all():
        is_member = m.owner_id == user_id or any(
            p.user_id == user_id and (getattr(p.status, "value", p.status) != "declined")
            for p in (m.participant_entries or [])
        )
        if not is_member:
            continue
        rng = _slot_range(m.start_time, m.end_time)
        if not rng:
            continue
        day_user_meetings.append((m, rng[0], rng[1]))
        if is_overlapping(req_s, req_e, rng[0], rng[1]):
            conflicting_meetings.append((m, rng[0], rng[1]))

    # 2. Check all active Tasks across the whole DB for user_id on day_str
    task_filters = [
        or_(
            Task.assigned_to_id == user_id,
            and_(Task.assigned_to_id.is_(None), Task.assigned_by_id == user_id)
        ),
        or_(
            Task.scheduled_date == day_str,
            Task.scheduled_date.like(f"{day_str}%"),
            and_(Task.scheduled_date.is_(None), Task.deadline.like(f"{day_str}%")),
            and_(Task.scheduled_date.is_(None), Task.start_date.like(f"{day_str}%")),
        ),
        Task.is_deleted == False,
        Task.status != TaskStatusEnum.completed,
        Task.scheduled_start_time.isnot(None),
        Task.scheduled_start_time != '',
    ]
    if exclude_task_id:
        task_filters.append(Task.id != exclude_task_id)

    tasks_res = await db.execute(select(Task).filter(*task_filters))
    day_user_tasks = []
    conflicting_tasks = []
    for t in tasks_res.scalars().all():
        rng = _slot_range(t.scheduled_start_time, t.scheduled_end_time)
        if not rng:
            continue
        day_user_tasks.append((t, rng[0], rng[1]))
        if is_overlapping(req_s, req_e, rng[0], rng[1]):
            conflicting_tasks.append((t, rng[0], rng[1]))

    # Build conflicts array
    conflicts = []
    for m, ms, me in conflicting_meetings:
        conflicts.append(format_conflict("meeting", m.id, "nurofin", m.title, ms, me))
    for t, ts, te in conflicting_tasks:
        conflicts.append(format_conflict("task", t.id, "nurofin", t.title, ts, te))

    is_busy = len(conflicting_meetings) > 0 or len(conflicting_tasks) > 0

    reasons = []
    if conflicting_meetings:
        reasons.append("busy with meetings")
    if conflicting_tasks:
        reasons.append("busy working on a task")
        
    # Check Google Calendar
    conflicting_google = []
    busy_blocks_google = []
    try:
        from datetime import datetime, timedelta
        import pytz
        from app.core.scheduling import parse_time
        
        req_start_dt = parse_time(req_s)
        req_end_dt = parse_time(req_e)
        req_end_is_midnight = req_e in ("00:00", "24:00")
        
        target_user_res = await db.execute(select(User).filter(User.id == user_id))
        target_user = target_user_res.scalars().first()
        if target_user and target_user.google_access_token:
            import asyncio
            from app.services.google_calendar import fetch_calendar_events
            time_min = datetime.fromisoformat(date + "T00:00:00+00:00")
            time_max = datetime.fromisoformat(date + "T23:59:59+00:00")
            g_events = await asyncio.wait_for(
                asyncio.to_thread(fetch_calendar_events, target_user, time_min, time_max),
                timeout=3.0,
            )
            tz_kolkata = pytz.timezone('Asia/Kolkata')
            
            for item in g_events:
                # Skip transparent (free) events
                if item.get('transparency') == 'transparent':
                    continue
                    
                st_dt_str = item['start'].get('dateTime')
                et_dt_str = item['end'].get('dateTime')
                st_date_str = item['start'].get('date')
                
                # Handle all-day events
                if st_date_str and not st_dt_str:
                    # All-day event marked as busy blocks the whole day
                    conflicts.append({
                        "type": "google_event",
                        "id": item.get('id'),
                        "source": "google_calendar",
                        "title": item.get('summary', 'Busy'),
                        "start_time": "00:00",
                        "end_time": "23:59"
                    })
                    conflicting_google.append(item)
                    busy_blocks_google.append({"start": "00:00", "end": "23:59"})
                    continue
                    
                if st_dt_str and et_dt_str:
                    try:
                        # Parse with timezone awareness
                        b_s_dt = datetime.fromisoformat(st_dt_str.replace('Z', '+00:00'))
                        b_e_dt = datetime.fromisoformat(et_dt_str.replace('Z', '+00:00'))
                        
                        # Convert to Asia/Kolkata
                        b_s_local = b_s_dt.astimezone(tz_kolkata)
                        b_e_local = b_e_dt.astimezone(tz_kolkata)
                        
                        # Compare dates (in case event spans multiple days in KolKata time)
                        if b_s_local.strftime('%Y-%m-%d') == date:
                            b_s = b_s_local.time()
                            b_e = b_e_local.time()
                            
                            # Standard overlap (handle end-of-day midnight cleanly)
                            b_s_min = b_s.hour * 60 + b_s.minute
                            b_e_min = (24 * 60) if (b_e.hour == 0 and b_e.minute == 0) else (b_e.hour * 60 + b_e.minute)
                            r_s_min = req_start_dt.hour * 60 + req_start_dt.minute
                            r_e_min = (24 * 60) if req_end_is_midnight else (req_end_dt.hour * 60 + req_end_dt.minute)
                            if r_s_min < b_e_min and r_e_min > b_s_min:
                                conflicting_google.append(item)
                                conflicts.append({
                                    "type": "google_event",
                                    "id": item.get('id'),
                                    "source": "google_calendar",
                                    "title": item.get('summary', 'Busy'),
                                    "start_time": b_s_local.strftime('%H:%M'),
                                    "end_time": b_e_local.strftime('%H:%M')
                                })
                            
                            busy_blocks_google.append({
                                "start": b_s_local.strftime('%H:%M'),
                                "end": b_e_local.strftime('%H:%M')
                            })
                    except Exception as e:
                        print(f"Failed parsing google event: {e}")
                        pass
    except Exception as e:
        print(f"Error checking google calendar: {e}")
        pass

    if conflicting_google:
        is_busy = True
        reasons.append("busy with Google Calendar event")
        
    status_color = "red" if is_busy else "green"
    all_busy_blocks = []
    for m, ms, me in day_user_meetings:
        all_busy_blocks.append({"type": "meeting", "title": m.title, "start_time": ms, "end_time": me})
    for t, ts, te in day_user_tasks:
        all_busy_blocks.append({"type": "task", "title": t.title, "start_time": ts, "end_time": te})
    for bbg in busy_blocks_google:
        try:
            all_busy_blocks.append({"type": "google_event", "title": "Google Calendar", "start_time": bbg["start"][:5], "end_time": bbg["end"][:5]})
        except Exception:
            pass
    all_busy_blocks.sort(key=lambda b: b["start_time"])

    alternative_times = []
    if is_busy:
        try:
            from datetime import datetime, timedelta
            from app.api.v1.endpoints.meetings import get_alternative_times

            req_start_dt = datetime.strptime(req_s, "%H:%M")
            req_end_dt = (
                datetime.combine(req_start_dt.date(), datetime.min.time()) + timedelta(days=1)
                if req_e in ("00:00", "24:00")
                else datetime.strptime(req_e, "%H:%M")
            )
            duration_mins = int((req_end_dt - req_start_dt).total_seconds() / 60)
            if duration_mins <= 0:
                duration_mins = 60

            busy_blocks = [{"start_time": b["start_time"], "end_time": b["end_time"]} for b in all_busy_blocks]

            # Suggest slots at/after the requested end time first, then earlier slots on the same day or next day (09:00-00:00).
            later_start_h = min(max(9, req_end_dt.hour if req_e not in ("00:00", "24:00") else 23), 23)
            later_alts = get_alternative_times(busy_blocks, day_str, duration_mins, start_hour=later_start_h, end_hour=24)
            earlier_alts = get_alternative_times(busy_blocks, day_str, duration_mins, start_hour=9, end_hour=24)
            seen_slots = set()
            merged = []
            for alt in [*later_alts, *earlier_alts]:
                key = (alt.get("date"), alt.get("start_time"), alt.get("end_time"))
                if key not in seen_slots:
                    seen_slots.add(key)
                    merged.append(alt)
            alternative_times = merged[:5]
        except Exception as e:
            print(f"Error calculating alternative times: {e}")
            pass

    return success_response(
        data={
            "is_busy": is_busy,
            "reasons": reasons,
            "conflicts": conflicts,
            "busy_blocks": all_busy_blocks,
            "status_color": status_color,
            "alternative_times": alternative_times,
        },
        message="Availability checked successfully"
    )

@router.get("/availability/today", response_model=APIResponse)
async def check_team_availability_today(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user)
) -> Any:
    # Get today's date string
    today_str = datetime.now().strftime("%Y-%m-%d")
    
    # Get all active users
    users_res = await db.execute(select(User).filter(User.is_deleted == False))
    users = users_res.scalars().all()
    user_ids = [u.id for u in users]
    
    if not user_ids:
        return success_response(data={}, message="No users found")
    
    # 1. Check Meetings for today
    meetings_res = await db.execute(
        select(MeetingParticipant.user_id).join(Meeting).filter(
            MeetingParticipant.user_id.in_(user_ids),
            MeetingParticipant.status != ParticipantStatusEnum.declined,
            Meeting.date == today_str,
            Meeting.is_deleted == False
        )
    )
    meeting_counts = {}
    for row in meetings_res:
        uid = row[0]
        meeting_counts[uid] = meeting_counts.get(uid, 0) + 1
        
    # 2. Check Tasks for today
    tasks_res = await db.execute(
        select(Task.assigned_to_id).filter(
            Task.assigned_to_id.in_(user_ids),
            Task.status != 'completed',
            or_(
                Task.scheduled_date == today_str,
                Task.due_date == today_str
            )
        )
    )
    task_counts = {}
    for row in tasks_res:
        uid = row[0]
        if uid:
            task_counts[uid] = task_counts.get(uid, 0) + 1
            
    availability_map = {}
    for u in users:
        total_events = meeting_counts.get(u.id, 0) + task_counts.get(u.id, 0)
        
        if total_events == 0:
            status = 'free'
            color = 'green'
        elif total_events <= 2:
            status = 'partial'
            color = 'orange'
        else:
            status = 'busy'
            color = 'red'
            
        availability_map[u.id] = {
            "status": status,
            "color": color,
            "count": total_events
        }
        
    return success_response(
        data=availability_map,
        message="Team availability fetched successfully"
    )
