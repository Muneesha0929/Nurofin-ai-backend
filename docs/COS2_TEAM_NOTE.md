# Chief of Staff 2.0: what changed and how to build on it

Branch `feat/cos2-core`. The old app (`/api/v1`, the Next.js screens) keeps working on the same database. 2.0 runs beside it at `/api/v2` (API) and `/cos/` (screens). Engine details: `docs/COS2_ENGINE.md`.

## What is new

- **One task engine** (`app/engine/`). Every change to a task goes through it, records an event, and reaches every open screen live. Edits from the old app sync both ways.
- **Codes.** Every task has a fixed key (`T19`) for the API and links. People see and type a path code, like the old app: `PROD-1.2.3` (department, objective, task, subtask). Subtask numbers are now stored, so deleting one no longer renumbers the rest.
- **Sir's priorities.** P1–P3 on a task or on a whole objective; an objective's priority reaches every task under it. Owners press "Got it". Department heads set them in their own department unless Sir already has.
- **Planning the day.**
  - A "To plan" list and a 9–7 clock: drag a task onto a time (15-minute steps).
  - Drop tasks onto a block to do them together. Drag a block's bottom edge to stretch it.
  - Drag a task back to the list to take it off the clock.
- **Drag a task anywhere it means something.**
  - Into a message, comment or note: its code goes in, and codes in messages open the task.
  - Onto a person: hand it over, with a reason.
  - Onto a P1/P2/P3 lane: set its priority (Sir and department heads).
  - Onto the add bar: add a subtask under it.
  - Onto search: open it.
  - Objectives drag the same way.
- **Add bar** at the bottom: `## department or objective`, `~ under a task`, `@ who does it`, `11-12`, `30m`, `tomorrow`. Adding under a department you are not in gives the task to that department's head.
- **Messages.** `@Name` adds that person to the recipients.
- **Sign-in.** Real sign-in for 2.0 with lockout, sign-out everywhere, and Sir resetting a password.
- **Runway** sheet, live.

## A task's life: old app vs 2.0

Done in 2.0:
- Create (department, objective, parent, owner)
- Edit, states (not started, in progress, paused, completed, reopen)
- Timer and work sessions
- Planned day and time
- Start date and expected date, with a reason when it moves
- Hand over with a reason
- Stuck, with a reason
- Something came up
- Priorities
- Subtasks, checklist, comments
- Private tasks
- Remove
- Per-task history and team activity
- Search

Not in 2.0 yet (decide before go-live):
1. **Verification.** Completed, then the reviewer verifies or rejects with a note. Main has `reviewer_id`, `verification_status`.
2. **Sir's warning flag** on tasks and objectives (`ceo_warned`, bulk warn, "warned" list).
3. **Notifications.** Main writes the bell notifications (assigned, transferred, comment, deadline, warning). 2.0 only shows live pop-ups, so someone who was offline misses them.
4. **Comments.** Main has replies, editing and attachments. 2.0 has plain comments, and an @mention in a comment does not notify anyone.
5. **Handover details.** Main also records progress, remaining work, a new deadline and notes, with a transfers list.
6. **First deadline** kept apart from the current one (`original_deadline`). 2.0 shows how many times a task moved and why.
7. **Bulk actions.** Change parent, deadline or status for many tasks at once.
8. **Links to meetings and projects** (`meeting_id`, `project_id`). These belong to those modules.
9. **Google / Outlook calendar sync** and the availability check from the planner.

## Building another module on 2.0

- Put it in `app/modules/<name>/`, the way `runway` is.
- Change tasks only through `app/engine/tasks.py`, never with SQL, so events, live updates and the old-app sync keep working.
- New tables or columns go in a new numbered step in `app/engine/schema.py`. Production Alembic is broken; the steps run at startup.
- Show tasks by `path_code` (or the title when there is none). Use `code` only in API calls and links.
- Run the tests: `pytest tests -q` (131 pass). Demo data: `PYTHONPATH=. python tests/engine/demo_seed.py`, then open `http://localhost:8050/cos/`.

## Before go-live

- Set a long random `SECRET_KEY`.
- Turn off `COS_ACCEPT_V1_TOKENS` once everyone uses `/cos`.
