"""Chief of Staff 2.0 core engine.

Small on purpose. Everything that changes a task goes through `app.engine.tasks`, which:
  1. checks permission with `app.engine.policy` (the only place permissions live),
  2. changes the rows in ONE transaction,
  3. writes ONE row to `cos_event` in that same transaction and calls pg_notify,
so a change can never happen without the live system hearing about it.

Old (v1) pages keep writing the `task` table directly. Database triggers (see `schema.py`) copy
their changes into the new columns and record an event for them too, so any update anywhere
reflects everywhere.

Modules (meetings, issues, features, ...) never import each other and never change core tables:
they connect through `cos_link`, listen to events, and ask `policy` for permissions.
"""
