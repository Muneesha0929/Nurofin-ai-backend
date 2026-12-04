from typing import Optional, Union
from datetime import datetime
from pydantic import BaseModel, field_validator
from app.models.task import TaskStatusEnum, TaskPriorityEnum
from app.schemas.user import UserBasic

class TaskBase(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[TaskStatusEnum] = TaskStatusEnum.todo
    priority: Optional[TaskPriorityEnum] = TaskPriorityEnum.medium
    ceo_priority: Optional[str] = None
    ceo_priority_set_at: Optional[Union[datetime, str]] = None
    deadline: Optional[Union[datetime, str]] = None
    progress: Optional[float] = 0.0
    source: Optional[str] = None
    parent_id: Optional[int] = None
    assigned_to_id: Optional[int] = None
    assigned_by_id: Optional[int] = None
    project_id: Optional[int] = None
    meeting_id: Optional[int] = None
    mom_id: Optional[int] = None
    scheduled_date: Optional[Union[datetime, str]] = None
    scheduled_start_time: Optional[str] = None
    scheduled_end_time: Optional[str] = None
    extended_time: Optional[float] = None
    pushed_to_next_day: Optional[bool] = False
    pushed_from_date: Optional[str] = None
    pushed_to_date: Optional[str] = None
    actual_completion_date: Optional[Union[datetime, str]] = None
    verification_status: Optional[str] = None
    verification_note: Optional[str] = None
    is_pinned: Optional[bool] = None
    ceo_warned: Optional[bool] = None
    ceo_warned_at: Optional[Union[datetime, str]] = None
    idempotency_key: Optional[str] = None
    created_at: Optional[Union[datetime, str]] = None

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, v):
        if isinstance(v, str):
            s = v.strip().lower()
            if s == "done":
                return TaskStatusEnum.completed
            return s or None
        return v

    @field_validator("priority", mode="before")
    @classmethod
    def _normalize_priority(cls, v):
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ("p1", "p2", "p3", ""):
                return TaskPriorityEnum.medium
            if s == "urgent":
                return TaskPriorityEnum.critical
            return s
        return v

    @field_validator("ceo_priority", mode="before")
    @classmethod
    def _normalize_ceo_priority(cls, v):
        if isinstance(v, str):
            s = v.strip().upper()
            return s or None
        return v

class TaskCreate(TaskBase):
    title: str

class TaskUpdate(TaskBase):
    pass

class TaskInDBBase(TaskBase):
    id: Optional[int] = None

    class Config:
        from_attributes = True

class Task(TaskInDBBase):
    assigned_to: Optional[UserBasic] = None
    assigned_by: Optional[UserBasic] = None

    class Config:
        from_attributes = True
