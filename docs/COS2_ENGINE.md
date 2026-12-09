# Chief of Staff 2.0 — the core engine

One engine owns every task, every timer, every message and every change. Each screen reads the same
data, so an edit made anywhere shows up everywhere, live.

## Where things live

| File | What it does |
|---|---|
| `app/engine/schema.py` | Database changes as numbered steps. Each step runs once and is recorded in `cos2_schema`. All steps run in one transaction, so a failure applies nothing. Append new steps; never edit one that has shipped. |
| `app/engine/policy.py` | **Every** permission rule: who can see, edit, assign, message and receive live updates. Never put a permission check anywhere else. |
| `app/engine/tasks.py` | Every task action (create, start, pause, complete, move, handover, block, sessions, comments, checklist, came-up, pins). |
| `app/engine/messages.py` | Messages to everyone, to departments or to people; replies; read receipts; withdrawing a message. |
| `app/engine/reads.py` | One read per screen: my day, team today, calendar, sheet, task detail, search, people. |
| `app/engine/timecalc.py` | Time worked = the union of sessions per Indian day, so overlapping sessions count once. Timers never close on their own. |
| `app/engine/snapshot.py` | Loads a task in one query (time taken and running timers included). |
| `app/engine/auth.py` | Sign-in, sign-out, sign out everywhere, change password, director reset to a temporary password, lockout after too many tries. |
| `app/modules/runway/` | The Runway sheet (CEO and directors). Reuses the old `cos_fin_*` tables, so nothing is migrated. |
| `app/web/cos/` | The screen itself, served at `/cos`: plain HTML, CSS and JS. No build step. |
| `app/engine/bus.py` | Live updates: listens to Postgres, filters through policy, replays after a reconnect. |
| `app/api/v2/` | HTTP routes, the stream ticket and the SSE stream. `install(app)` mounts them. |

## The one rule

Every change is **one transaction**: check policy → make the change → write one row to `cos_event`
(append-only) → `pg_notify('cos_events', id)` → commit → return the latest task.
The notification is delivered only on commit, so nobody ever sees a change that was rolled back.

Old (v1) pages still write to `task` directly. The trigger `cos_task_sync` keeps the old and new
columns in step, and `cos_task_v1_event` records those edits as `source='v1'` events. Old-page
edits therefore show up live too.

## Saves from two people at once

Every write sends the task's `version`. If someone else saved first, the API returns **409** with
the latest task, and nothing is overwritten. Creates carry a `client_key`, so a double-click
creates only one task.

## Live updates (SSE)

1. `POST /api/v2/stream/ticket` → `{ticket}`: valid for 60 s, usable once.
2. `GET /api/v2/stream?ticket=…` (EventSource). Each message's `id` is the event id.
3. On reconnect the browser sends `Last-Event-ID` (or `?last=`). The server replays what was missed;
   if the gap is more than 24 h or more than 1000 events, it sends `resync` and the screen reloads.
4. Heartbeat every 25 s. When a task leaves your view (it was handed to another department), you get
   `{id, code, out_of_view: true}` with no task data.

## Endpoints (`/api/v2`)

| Group | Endpoints |
|---|---|
| Reads | `GET /me`, `/me/day`, `/team/today`, `/calendar`, `/sheet`, `/search`, `/people`, `/tasks/{code}`, `/messages` |
| Tasks | `POST /tasks`, `PATCH`/`DELETE /tasks/{code}`, `POST /tasks/{code}/start\|pause\|complete\|reopen\|state\|move\|handover\|block\|unblock` |
| Time | `POST /tasks/{code}/sessions`, `PATCH`/`DELETE /sessions/{id}` |
| Task panel | `POST /tasks/{code}/comments`, `POST /tasks/{code}/checklist`, `PATCH`/`DELETE /tasks/{code}/checklist/{item_id}` |
| Day | `POST /came-up` (all or nothing; moves the ticked tasks to tomorrow), `POST /pins` |
| Messages | `POST /messages`, `POST /messages/{id}/read`, `DELETE /messages/{id}` |
| Sign-in | `POST /auth/login`, `/auth/logout` (`{everywhere: true}` signs out every device), `/auth/password`, `POST /people/{id}/reset-password` |
| Priorities | `GET /priorities`, `POST /tasks/{code}/priority`, `/priority/ack`, `/private`, `GET /activity` |
| Runway | `GET /runway`, `POST /runway/cells`, `POST /runway/expenses/{id}/from`, `PATCH /runway/rows/{kind}/{id}` |
| Live | `POST /stream/ticket`, `GET /stream` |

Errors always look like this: `{"error": {"code": "...", "message": "..."}}`.

## Sir's priorities

* Only directors (Sir) and heads of department set P1, P2 and P3. A head can't change a priority Sir set.
  Employees can't set priority; they press **Got it** to show they have it.
* A priority flows down to every open subtask (one recursive query). Clearing it clears the copies.
* Handing a task over resets "Got it", so the new owner has to acknowledge it.
* The old app's `ceo_priority` columns hold the same value. A trigger keeps them in step.

## Codes, objectives and planning the day (schema step 8)

**Two codes per task.** `task.code` is a fixed key (`T<id>`): the API and links use it, and it never changes. `task.path_code` is what people see and type, e.g. `PROD-1.2.3` (department, objective, sub-objective, task, subtask), the same as the old app. The path code changes when a task moves to another objective, so it can never be the key. Tasks not under an objective have no path code; the screens show their title. Search and `GET /tasks/{code}` accept either code.

**Subtask numbers are stored** (`child_seq`, handed out from the parent's `next_sub_seq`). The old app numbered subtasks by position, so deleting one renumbered the rest; now a number stays with its task. Existing numbers were kept by the backfill. The old app reads the stored numbers once the engine is ready.

**Objective priority.** Sir (directors only) can set P1–P3 on an objective: `POST /objectives/{id}/priority`. It flows to every task under it, including sub-objectives' tasks, unless the sub-objective has its own mark. It only fills blanks: a priority set on a task itself always wins. Clearing it removes only what it gave (`priority_from_objective`).

**Time slots.** `plan_start`/`plan_end` on a task (kept in step with the old `scheduled_*_time` strings by trigger). `POST /plan {codes, date, start, end, reason}` gives one or more tasks a time; tasks with the same owner, day, start and end show as one block (stack related work: three security tasks, 11:00–12:00). `start: null` takes them off the clock. Moving a task due today or earlier to a later day needs a reason.

**Adding a task.** The bar at the bottom of the desk: `## objective`, `~ parent task`, `@ person`, `11-12`, `30m`, `tomorrow`. Filing under a department you are not in gives it to that department's HOD. `GET /tree` feeds the picker (this quarter's objectives, parents first).

## Who sees what

`COS_OPEN_TEAM=true` (the default): everyone sees everyone's tasks and day, because the team is small.
The rules for editing are unchanged. A task marked **private** is seen only by its owner, its creator
and the directors. If a task turns private while someone has it open, their screen gets `out_of_view`.
Runway is for directors only (`policy.can_see_runway`).

## Sign-in

* A session id sits inside the token and is checked on every call, so signing out really ends it.
* 5 wrong passwords for one email, or 30 from one IP, within 15 minutes → wait (HTTP 429).
* A reset password is temporary: until it is changed, only `/me`, `/auth/password` and `/auth/logout` work.
* `COS_ACCEPT_V1_TOKENS=true` lets old-app tokens in while both apps run. Turn it off once everyone uses
  `/cos`, because old tokens can't be signed out.
* **Before go-live set a real `SECRET_KEY`.** With the default key the server warns on startup and
  directors see a warning on screen.

## The demo

```bash
../Nurofin-ai-backend/.venv/bin/python tests/engine/demo_seed.py
```

This recreates `cos2_demo` with 8 made-up people and their tasks. The launch config `cos2-demo` serves it on
port 8050; open `http://localhost:8050/cos/`. The sign-ins are in `demo_seed.py`.

## Speed budget

One call per screen, at most 200 rows, then cursor paging. Every response carries a
`Server-Timing` header; anything over 150 ms is logged as a warning. Measured on 10,000 tasks,
every screen is under 150 ms.

## Running the tests

Everything (engine and old tests): `../Nurofin-ai-backend/.venv/bin/python -m pytest tests -q`.
The tests need a local Postgres (default `127.0.0.1:5499`). They recreate `cos2_test` on every run.

```bash
pip install -r requirements-dev.txt
../Nurofin-ai-backend/.venv/bin/python -m pytest tests/engine -q
```

Set `COS_TEST_DATABASE_URL` to use another server. The database name must contain `test`.

## Adding a module later

A module lives in `app/modules/<name>/`. It owns its own tables, links to tasks through `cos_link`
or its own `task_id` column, and reacts to events. It never imports another module and never
alters core tables. Its permission rules go in `policy.py`.
