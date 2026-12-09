from sqlalchemy import Column, Integer, String, Enum, ForeignKey, Float, Text, Boolean, DateTime, Date, SmallInteger, event, inspect as sa_inspect, text
from sqlalchemy.orm import relationship
import enum
from app.db.base_class import Base


class TaskStatusEnum(str, enum.Enum):
    todo = "todo"
    in_progress = "in_progress"
    review = "review"
    completed = "completed"
    blocked = "blocked"


class TaskPriorityEnum(str, enum.Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class Task(Base):
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True, nullable=False)
    description = Column(Text, nullable=True)
    status = Column(Enum(TaskStatusEnum), default=TaskStatusEnum.todo)
    priority = Column(Enum(TaskPriorityEnum), default=TaskPriorityEnum.medium)
    # CEO-set priority: P1 | P2 | P3 | null (only the CEO may set or change this)
    ceo_priority = Column(String, nullable=True)
    ceo_priority_set_at = Column(DateTime, nullable=True)
    ceo_priority_set_by_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    deadline = Column(String)  # the CURRENT deadline; changes go through "Extend deadline" with a reason
    original_deadline = Column(String, nullable=True)  # the first deadline ever saved; never changes afterwards
    start_date = Column(String, nullable=True)
    scheduled_date = Column(String, nullable=True)
    scheduled_start_time = Column(String, nullable=True)
    scheduled_end_time = Column(String, nullable=True)
    estimated_hours = Column(Float, nullable=True)
    progress = Column(Float, default=0.0)
    source = Column(String)
    extended_time = Column(Float, nullable=True)
    pushed_to_next_day = Column(Boolean, default=False)
    actual_completion_date = Column(String, nullable=True)
    verification_status = Column(String(20), nullable=True)  # None / 'pending' / 'verified' / 'rejected'
    verified_by_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)
    verification_note = Column(Text, nullable=True)
    is_pinned = Column(Boolean, default=False)
    pinned_by_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    pinned_at = Column(DateTime, nullable=True)
    ceo_warned = Column(Boolean, default=False)
    ceo_warned_at = Column(DateTime, nullable=True)
    ceo_warned_by_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    idempotency_key = Column(String, unique=True, index=True, nullable=True)

    assigned_to_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    assigned_by_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    reviewer_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    project_id = Column(Integer, ForeignKey("project.id"), nullable=True)
    meeting_id = Column(Integer, ForeignKey("meeting.id"), nullable=True)
    mom_id = Column(Integer, ForeignKey("meeting_extracted_tasks.id"), nullable=True)
    parent_id = Column(Integer, ForeignKey("task.id"), nullable=True)
    quarter_id = Column(Integer, ForeignKey("quarter.id"), nullable=True)

    # ---- Chief of Staff 2.0 (app/engine). The engine writes these; triggers keep the v1 columns above in step.
    org_id = Column(Integer, nullable=False, server_default=text("1"))
    code = Column(String(24), nullable=True)
    owner_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    dept_id = Column(Integer, ForeignKey("cos_department.id"), nullable=True)
    state = Column(String(16), nullable=False, server_default=text("'not_started'"))
    plan_date = Column(Date, nullable=True)
    begin_date = Column(Date, nullable=True)
    due_date = Column(Date, nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    estimate_minutes = Column(Integer, nullable=True)
    priority_level = Column(SmallInteger, nullable=True)
    came_up = Column(Boolean, nullable=False, server_default=text("false"))
    blocked = Column(Boolean, nullable=False, server_default=text("false"))
    blocked_reason = Column(Text, nullable=True)
    blocked_at = Column(DateTime(timezone=True), nullable=True)
    moved_from = Column(Date, nullable=True)
    moved_reason = Column(Text, nullable=True)
    move_count = Column(Integer, nullable=False, server_default=text("0"))
    sort_key = Column(Float, nullable=True)
    version = Column(Integer, nullable=False, server_default=text("1"))

    assigned_to = relationship("User", foreign_keys=[assigned_to_id], back_populates="assigned_tasks")
    assigned_by = relationship("User", foreign_keys=[assigned_by_id], back_populates="created_tasks")
    reviewer = relationship("User", foreign_keys=[reviewer_id])
    parent = relationship("Task", remote_side=[id], back_populates="subtasks")
    subtasks = relationship("Task", back_populates="parent", primaryjoin="and_(Task.id==remote(Task.parent_id), Task.is_deleted==False)")
    project = relationship("Project", back_populates="tasks")
    meeting = relationship("Meeting")


# Whatever code saves a first deadline (Task Center, meetings, imports), keep the original date.
@event.listens_for(Task, "before_insert")
def _remember_original_deadline_on_insert(mapper, connection, target):
    if target.deadline and not target.original_deadline:
        target.original_deadline = target.deadline


@event.listens_for(Task, "before_update")
def _remember_original_deadline_on_update(mapper, connection, target):
    if target.original_deadline:
        return
    changed = sa_inspect(target).attrs.deadline.history
    first = (changed.deleted[0] if changed.deleted else None) or target.deadline
    if first:
        target.original_deadline = first
