from fastapi import APIRouter
from app.api.v1.endpoints import (
    auth,
    users,
    projects,
    tasks,
    meetings,
    dashboard,
    conversations,
    notifications,
    planner,
    workcenter,
    knowledge,
    stream,
    documents,
    issues,
    issues_external,
    integrations,
    finance,
)

api_router = APIRouter()

api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(projects.router, prefix="/projects", tags=["projects"])
api_router.include_router(tasks.router, prefix="/tasks", tags=["tasks"])
api_router.include_router(meetings.router, prefix="/meetings", tags=["meetings"])
api_router.include_router(dashboard.router, prefix="/dashboard", tags=["dashboard"])
api_router.include_router(conversations.router, prefix="/conversations", tags=["conversations"])
api_router.include_router(notifications.router, prefix="/notifications", tags=["notifications"])
api_router.include_router(planner.router, prefix="/planner", tags=["planner"])
api_router.include_router(workcenter.router, prefix="/workcenter", tags=["workcenter"])
api_router.include_router(knowledge.router, prefix="/knowledge", tags=["knowledge"])
api_router.include_router(stream.router, prefix="/stream", tags=["stream"])
api_router.include_router(documents.router, prefix="/documents", tags=["documents"])
api_router.include_router(issues.router, prefix="/issues", tags=["issues"])
api_router.include_router(issues_external.router, prefix="/issues", tags=["issues"])
api_router.include_router(integrations.router, prefix="/integrations", tags=["integrations"])
api_router.include_router(finance.router, prefix="/finance", tags=["finance"])
from app.api.v1.endpoints import targets
api_router.include_router(targets.router, prefix="/targets", tags=["targets"])
from app.api.v1.endpoints import department_targets
api_router.include_router(department_targets.router, prefix="/department-targets", tags=["department-targets"])
from app.api.v1.endpoints import runway
api_router.include_router(runway.router, prefix="/runway", tags=["runway"])
from app.api.v1.endpoints import product_features
api_router.include_router(product_features.router, prefix="/product-features", tags=["product-features"])
from app.api.v1.endpoints import my_meetings
api_router.include_router(my_meetings.router, prefix="/my-meetings", tags=["my-meetings"])
from app.api.v1.endpoints import timeline
api_router.include_router(timeline.router, prefix="/timeline", tags=["timeline"])
from app.api.v1.endpoints import priorities
api_router.include_router(priorities.router, prefix="/priorities", tags=["priorities"])
from app.api.v1.endpoints import events
api_router.include_router(events.router, prefix="/events", tags=["events"])
from app.api.v1.endpoints import feedback
api_router.include_router(feedback.router, prefix="/feedback", tags=["feedback"])
