"""Who can see and do what. The ONLY place permission rules live.

Every list (`scope_tasks`), every action (`can_edit`, `can_assign_to`, ...) and every live message
(`can_see_event`) asks this file. Never write a permission check inline anywhere else.

Roles
  Director  user.role in DIRECTOR_ROLES (the CEO). Sees and does everything.
  HOD       leads one or more departments (cos_department.hod_id).
  Employee  everyone else; a member of zero or more departments.

Open team (settings.COS_OPEN_TEAM, on by default): Nurofin is one small team, so everyone can SEE
everyone's tasks and day. Changing things still follows the table below. A task marked private is
seen only by its owner, whoever created it, and the directors.

                         Employee                 HOD                        Director
  See a task             all (open team)*         all (open team)*           all
  Edit/start/complete    own tasks                anything in own depts      all
  Assign / hand over to  self                     self + own dept members    anyone
  Set priority P1-P3     no                       own depts, unless Sir set  anyone (locks it as Sir's)
  Post a message to      depts/people             depts/people               anyone, or everyone
  Runway                 no                       no                         the CEO (RUNWAY_ALLOWED_EMAILS)
  * with open team off: own dept, own, created
"""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

DIRECTOR_ROLES = frozenset({"ceo", "super_admin"})


def open_team() -> bool:
    return bool(getattr(settings, "COS_OPEN_TEAM", True))


@dataclass(frozen=True)
class Actor:
    id: int
    name: str
    role: str
    email: str = ""
    member_of: frozenset = field(default_factory=frozenset)   # dept ids (incl. the ones they lead)
    leads: frozenset = field(default_factory=frozenset)       # dept ids they are HOD of
    team: frozenset = field(default_factory=frozenset)        # user ids in the depts they lead

    @property
    def is_director(self) -> bool:
        return self.role in DIRECTOR_ROLES

    @property
    def is_hod(self) -> bool:
        return bool(self.leads)


async def load_actor(db: AsyncSession, user_id: int) -> Actor | None:
    """One round trip: the user, the departments they belong to or lead, and their team."""
    row = (await db.execute(sa.text("""
        WITH d AS (
            SELECT id, hod_id FROM cos_department WHERE NOT COALESCE(is_deleted, false)
        ),
        mine AS (
            SELECT id AS dept_id, (hod_id = :u) AS leads FROM d
            WHERE hod_id = :u OR EXISTS (SELECT 1 FROM cos_department_member m WHERE m.department_id = d.id AND m.user_id = :u)
        )
        SELECT u.id, COALESCE(u.full_name, u.email), lower(COALESCE(u.role, 'employee')), lower(COALESCE(u.email, '')),
               COALESCE((SELECT array_agg(dept_id) FROM mine), '{}'),
               COALESCE((SELECT array_agg(dept_id) FROM mine WHERE leads), '{}'),
               COALESCE((SELECT array_agg(DISTINCT x.uid) FROM (
                    SELECT m.user_id AS uid FROM cos_department_member m
                    WHERE m.department_id IN (SELECT dept_id FROM mine WHERE leads)
                    UNION SELECT d.hod_id FROM d WHERE d.id IN (SELECT dept_id FROM mine WHERE leads)
               ) x WHERE x.uid IS NOT NULL), '{}')
        FROM "user" u
        WHERE u.id = :u AND COALESCE(u.is_active, true) AND NOT COALESCE(u.is_deleted, false)
    """), {"u": user_id})).first()
    if not row:
        return None
    return Actor(id=row[0], name=row[1], role=row[2], email=row[3], member_of=frozenset(row[4]),
                 leads=frozenset(row[5]), team=frozenset(row[6]))


# --------------------------------------------------------------------------- tasks

def scope_sql(actor: Actor, alias: str = "t") -> tuple[str, dict]:
    """SQL condition + params: the tasks this actor may see. Use it on every task list."""
    if actor.is_director:
        return "true", {}
    mine = f"{alias}.owner_id = :scope_me OR {alias}.assigned_by_id = :scope_me"
    if open_team():
        return f"(NOT COALESCE({alias}.is_private, false) OR {mine})", {"scope_me": actor.id}
    sql = f"({mine}"
    if actor.member_of:
        sql += f" OR {alias}.dept_id = ANY(:scope_depts)"
    return sql + ")", {"scope_me": actor.id, "scope_depts": sorted(actor.member_of)}


def can_view(actor: Actor, task) -> bool:
    if task is None or task["is_deleted"]:
        return False
    if actor.is_director or task["owner_id"] == actor.id or task["assigned_by_id"] == actor.id:
        return True
    if task.get("is_private"):
        return False
    if open_team():
        return True
    return task["dept_id"] is not None and task["dept_id"] in actor.member_of


def can_edit(actor: Actor, task) -> bool:
    """Edit, start, pause, complete, move, block, log time on."""
    if not can_view(actor, task):
        return False
    if actor.is_director or task["owner_id"] == actor.id:
        return True
    if task["dept_id"] is not None and task["dept_id"] in actor.leads:
        return True
    # a task nobody owns yet: whoever created it may still shape it
    return task["owner_id"] is None and task["assigned_by_id"] == actor.id


def can_delete(actor: Actor, task) -> bool:
    """Remove a task: the owner, whoever created it, their HOD, or the Director."""
    if not can_view(actor, task):
        return False
    return (actor.is_director or task["owner_id"] == actor.id or task["assigned_by_id"] == actor.id
            or (task["dept_id"] is not None and task["dept_id"] in actor.leads))


def can_assign_to(actor: Actor, user_id: int | None) -> bool:
    if user_id is None or user_id == actor.id or actor.is_director:
        return True
    return user_id in actor.team


def can_set_priority(actor: Actor, task) -> bool:
    """P1-P3 is a signal from above. Directors set it on anything (and it becomes Sir's, locked);
    an HOD sets it on their department's tasks unless Sir already set it; nobody else does."""
    if not can_view(actor, task):
        return False
    if actor.is_director:
        return True
    if task.get("ceo_priority"):
        return False
    return task["dept_id"] is not None and task["dept_id"] in actor.leads


def can_prioritise_for(actor: Actor, owner_id: int) -> bool:
    """Setting a priority while creating a task for `owner_id`."""
    return actor.is_director or (actor.is_hod and (owner_id == actor.id or owner_id in actor.team))


def can_acknowledge_priority(actor: Actor, task) -> bool:
    return task["owner_id"] == actor.id


def can_make_private(actor: Actor, task) -> bool:
    return actor.is_director or task["owner_id"] == actor.id or task["assigned_by_id"] == actor.id


def can_edit_session(actor: Actor, session_user_id: int, task) -> bool:
    """Log or correct time: your own, on a task you can change; HODs and the Director can correct anyone's."""
    if not can_view(actor, task):
        return False
    if actor.is_director or (task["dept_id"] is not None and task["dept_id"] in actor.leads):
        return True
    return session_user_id == actor.id and can_edit(actor, task)


def can_see_department(actor: Actor, dept_id: int | None) -> bool:
    return dept_id is None or actor.is_director or open_team() or dept_id in actor.member_of


# --------------------------------------------------------------------------- people and messages

def can_see_person(actor: Actor, user_id: int, user_depts: frozenset) -> bool:
    return actor.is_director or open_team() or user_id == actor.id or bool(actor.member_of & user_depts)


def can_message(actor: Actor, *, to_all: bool, dept_ids: set, user_ids: set, director_ids: set) -> bool:
    """Everyone-at-once is for directors. Otherwise: open team -> any department or person;
    closed team -> your own departments, your team and the directors."""
    if actor.is_director:
        return True
    if to_all:
        return False
    if open_team():
        return True
    if not dept_ids <= set(actor.member_of):
        return False
    allowed_people = set(actor.team) | director_ids | {actor.id}
    return user_ids <= allowed_people


def message_scope_sql(actor: Actor, alias: str = "m") -> tuple[str, dict]:
    """SQL condition + params: the messages this actor may read."""
    if actor.is_director:
        return "true", {}
    return (f"({alias}.to_all OR {alias}.author_id = :msg_me OR :msg_me = ANY({alias}.to_users) "
            f"OR {alias}.to_depts && CAST(:msg_depts AS integer[]))",
            {"msg_me": actor.id, "msg_depts": sorted(actor.member_of)})


def can_withdraw_message(actor: Actor, author_id: int) -> bool:
    return author_id == actor.id or actor.is_director


def can_see_read_receipts(actor: Actor, author_id: int) -> bool:
    return author_id == actor.id or actor.is_director


# --------------------------------------------------------------------------- live events

def can_see_runway(actor: Actor) -> bool:
    if actor.role != "ceo":
        return False
    allowed = [e.strip().lower() for e in (getattr(settings, "RUNWAY_ALLOWED_EMAILS", "") or "").split(",") if e.strip()]
    return not allowed or actor.email in allowed


def can_see_event(actor: Actor, ev) -> bool:
    """Same rule for every event that isn't about a task (tasks are checked against the task itself,
    see bus.render_for): messages, runway, and any module's events."""
    if str(ev.get("type") or "").startswith("runway."):
        return can_see_runway(actor)
    if actor.is_director or ev["scope_all"]:
        return True
    if actor.id in (ev["scope_users"] or ()) or ev["actor_id"] == actor.id:
        return True
    return bool(actor.member_of.intersection(ev["scope_depts"] or ()))
