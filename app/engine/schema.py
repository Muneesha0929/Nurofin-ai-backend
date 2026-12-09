"""The engine's database changes, as numbered steps.

Why not plain Alembic: production's alembic history is broken (every `alembic upgrade head` fails
on "Initial schema"), so the schema only changes at app startup. Instead of more ad-hoc
"ADD COLUMN IF NOT EXISTS" lists, the engine keeps a proper, ordered migration list here:

  * each step has a number and runs ONCE; `cos2_schema` records which steps ran,
  * all pending steps run in ONE transaction under an advisory lock (one worker at a time),
  * if any step fails, nothing is applied and the v2 API answers 503 until it is fixed;
    the old pages keep working.

Rules for new steps: append, never edit a step that has shipped, never reorder.
The same `apply()` runs from app startup and from tests; `alembic/versions/*_cos2_engine.py`
calls it too, so a database with a working alembic history gets the identical schema.
"""
from __future__ import annotations

import sqlalchemy as sa

ADVISORY_LOCK = 742026120801
ENGINE_FLAG = "SELECT set_config('cos.engine', '1', true)"


def _ddl(bind, sql: str) -> None:
    """Run raw SQL with no parameters (the driver would read % as a placeholder)."""
    bind.exec_driver_sql(sql.replace("%", "%%"))


def _cols(bind, table: str) -> set:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


# --------------------------------------------------------------------------- step 1: new tables

STEP1 = """
CREATE TABLE IF NOT EXISTS cos_event (
    id           BIGSERIAL PRIMARY KEY,
    org_id       INTEGER NOT NULL DEFAULT 1,
    at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor_id     INTEGER REFERENCES "user"(id),
    type         VARCHAR(48) NOT NULL,
    entity_type  VARCHAR(24) NOT NULL,
    entity_id    BIGINT NOT NULL,
    scope_all    BOOLEAN NOT NULL DEFAULT false,
    scope_depts  INTEGER[] NOT NULL DEFAULT '{}',
    scope_users  INTEGER[] NOT NULL DEFAULT '{}',
    source       VARCHAR(12) NOT NULL DEFAULT 'v2',
    data         JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS ix_cos_event_entity ON cos_event (entity_type, entity_id, id);
CREATE INDEX IF NOT EXISTS ix_cos_event_at ON cos_event (at);

CREATE TABLE IF NOT EXISTS cos_work_session (
    id          BIGSERIAL PRIMARY KEY,
    org_id      INTEGER NOT NULL DEFAULT 1,
    task_id     INTEGER NOT NULL REFERENCES task(id),
    user_id     INTEGER NOT NULL REFERENCES "user"(id),
    started_at  TIMESTAMPTZ NOT NULL,
    ended_at    TIMESTAMPTZ,
    source      VARCHAR(12) NOT NULL DEFAULT 'timer',
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_deleted  BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT ck_cos_session_source CHECK (source IN ('timer', 'manual', 'came_up')),
    CONSTRAINT ck_cos_session_order CHECK (ended_at IS NULL OR ended_at >= started_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_cos_session_open
    ON cos_work_session (task_id, user_id) WHERE ended_at IS NULL AND NOT is_deleted;
CREATE INDEX IF NOT EXISTS ix_cos_session_user_start ON cos_work_session (user_id, started_at) WHERE NOT is_deleted;
CREATE INDEX IF NOT EXISTS ix_cos_session_task ON cos_work_session (task_id) WHERE NOT is_deleted;
CREATE INDEX IF NOT EXISTS ix_cos_session_running ON cos_work_session (user_id) WHERE ended_at IS NULL AND NOT is_deleted;

CREATE TABLE IF NOT EXISTS cos_link (
    id          BIGSERIAL PRIMARY KEY,
    org_id      INTEGER NOT NULL DEFAULT 1,
    from_type   VARCHAR(24) NOT NULL,
    from_id     BIGINT NOT NULL,
    to_type     VARCHAR(24) NOT NULL,
    to_id       BIGINT NOT NULL,
    kind        VARCHAR(24) NOT NULL DEFAULT 'related',
    created_by  INTEGER REFERENCES "user"(id),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ux_cos_link UNIQUE (from_type, from_id, to_type, to_id, kind)
);
CREATE INDEX IF NOT EXISTS ix_cos_link_to ON cos_link (to_type, to_id);

CREATE TABLE IF NOT EXISTS cos_code_counter (
    prefix      VARCHAR(12) PRIMARY KEY,
    next_value  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS cos_user_pin (
    user_id     INTEGER NOT NULL REFERENCES "user"(id),
    kind        VARCHAR(8) NOT NULL,
    target_id   INTEGER NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, kind, target_id),
    CONSTRAINT ck_cos_pin_kind CHECK (kind IN ('user', 'task'))
);

CREATE TABLE IF NOT EXISTS cos_message (
    id          BIGSERIAL PRIMARY KEY,
    org_id      INTEGER NOT NULL DEFAULT 1,
    author_id   INTEGER NOT NULL REFERENCES "user"(id),
    parent_id   BIGINT REFERENCES cos_message(id),
    task_id     INTEGER REFERENCES task(id),
    body        TEXT NOT NULL,
    important   BOOLEAN NOT NULL DEFAULT false,
    to_all      BOOLEAN NOT NULL DEFAULT false,
    to_depts    INTEGER[] NOT NULL DEFAULT '{}',
    to_users    INTEGER[] NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_deleted  BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS ix_cos_message_created ON cos_message (created_at DESC);
CREATE INDEX IF NOT EXISTS ix_cos_message_parent ON cos_message (parent_id);

CREATE TABLE IF NOT EXISTS cos_message_read (
    message_id  BIGINT NOT NULL REFERENCES cos_message(id),
    user_id     INTEGER NOT NULL REFERENCES "user"(id),
    read_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (message_id, user_id)
);

-- The event log is append-only. Not even the app can rewrite history.
CREATE OR REPLACE FUNCTION cos_event_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'cos_event is append-only';
END $$;
DROP TRIGGER IF EXISTS trg_cos_event_append_only ON cos_event;
CREATE TRIGGER trg_cos_event_append_only BEFORE UPDATE OR DELETE ON cos_event
    FOR EACH ROW EXECUTE FUNCTION cos_event_append_only();
"""


def step1_tables(bind) -> None:
    _ddl(bind, STEP1)


# --------------------------------------------------------------------------- step 2: new task columns

TASK_COLUMNS = [
    ("org_id", "INTEGER NOT NULL DEFAULT 1"),
    ("code", "VARCHAR(24)"),
    ("owner_id", 'INTEGER REFERENCES "user"(id)'),
    ("dept_id", "INTEGER REFERENCES cos_department(id)"),
    ("state", "VARCHAR(16) NOT NULL DEFAULT 'not_started'"),
    ("plan_date", "DATE"),
    ("begin_date", "DATE"),
    ("due_date", "DATE"),
    ("completed_at", "TIMESTAMPTZ"),
    ("estimate_minutes", "INTEGER"),
    ("priority_level", "SMALLINT"),
    ("came_up", "BOOLEAN NOT NULL DEFAULT false"),
    ("blocked", "BOOLEAN NOT NULL DEFAULT false"),
    ("blocked_reason", "TEXT"),
    ("blocked_at", "TIMESTAMPTZ"),
    ("moved_from", "DATE"),
    ("moved_reason", "TEXT"),
    ("move_count", "INTEGER NOT NULL DEFAULT 0"),
    ("sort_key", "DOUBLE PRECISION"),
    ("version", "INTEGER NOT NULL DEFAULT 1"),
]


def step2_task_columns(bind) -> None:
    have = _cols(bind, "task")
    for name, ddl in TASK_COLUMNS:
        if name in have:
            continue
        _ddl(bind, f"ALTER TABLE task ADD COLUMN {name} {ddl}")
    _ddl(bind, """
        ALTER TABLE task DROP CONSTRAINT IF EXISTS ck_task_state;
        ALTER TABLE task ADD CONSTRAINT ck_task_state
            CHECK (state IN ('not_started', 'in_progress', 'paused', 'completed'));
        ALTER TABLE task DROP CONSTRAINT IF EXISTS ck_task_priority_level;
        ALTER TABLE task ADD CONSTRAINT ck_task_priority_level
            CHECK (priority_level IS NULL OR priority_level BETWEEN 1 AND 3);
        ALTER TABLE task DROP CONSTRAINT IF EXISTS ck_task_estimate;
        ALTER TABLE task ADD CONSTRAINT ck_task_estimate
            CHECK (estimate_minutes IS NULL OR estimate_minutes BETWEEN 0 AND 100000);
    """)


# --------------------------------------------------------------------------- step 3: shared SQL functions

STEP3 = r"""
-- A person's home department: the lowest-id department they lead or belong to.
CREATE OR REPLACE FUNCTION cos_primary_dept(uid INTEGER) RETURNS INTEGER LANGUAGE sql STABLE AS $$
    SELECT min(d.id) FROM cos_department d
    WHERE COALESCE(d.is_deleted, false) = false
      AND (d.hod_id = uid OR EXISTS (SELECT 1 FROM cos_department_member m
                                     WHERE m.department_id = d.id AND m.user_id = uid))
$$;

-- Task code prefix for a department. A copy of app/services/cos_codes.dept_short_code (the rule the
-- rest of the app shows), so tasks read PROD-112, BD-7 ... tests/engine/test_codes.py keeps them equal.
CREATE OR REPLACE FUNCTION cos_code_prefix(did INTEGER) RETURNS VARCHAR LANGUAGE plpgsql STABLE AS $$
DECLARE
    d RECORD;
    explicit VARCHAR;
    low VARCHAR;
    words TEXT[];
    w TEXT;
    initials TEXT := '';
    consonants TEXT;
    i INTEGER;
    defaults TEXT[][] := ARRAY[
        ['business development', 'BD'], ['marketing', 'MKT'], ['compliance', 'CMP'], ['operations', 'OPS'],
        ['it', 'IT'], ['infrastructure', 'IT'], ['finance', 'FIN'], ['customer success', 'CS']];
BEGIN
    IF did IS NULL THEN RETURN 'T'; END IF;
    SELECT id, name, short_code INTO d FROM cos_department WHERE id = did;
    IF NOT FOUND THEN RETURN 'T'; END IF;
    explicit := left(upper(regexp_replace(ltrim(btrim(COALESCE(d.short_code, '')), '#'), '[^A-Za-z0-9]', '', 'g')), 10);
    IF explicit <> '' THEN RETURN explicit; END IF;
    low := lower(btrim(COALESCE(d.name, '')));
    FOR i IN 1 .. array_length(defaults, 1) LOOP
        IF low = defaults[i][1] OR low LIKE defaults[i][1] || ' %' OR low LIKE defaults[i][1] || ',%' THEN
            RETURN defaults[i][2];
        END IF;
    END LOOP;
    words := ARRAY(SELECT x FROM unnest(regexp_split_to_array(COALESCE(d.name, ''), '[^A-Za-z0-9]+')) WITH ORDINALITY AS u(x, n)
                   WHERE x <> '' AND lower(x) NOT IN ('and', 'of', 'the', 'for', 'in') ORDER BY n);
    IF COALESCE(array_length(words, 1), 0) >= 2 THEN
        FOR i IN 1 .. LEAST(array_length(words, 1), 4) LOOP
            initials := initials || upper(left(words[i], 1));
        END LOOP;
        IF length(initials) >= 2 THEN RETURN initials; END IF;
    END IF;
    IF COALESCE(array_length(words, 1), 0) >= 1 THEN
        w := upper(words[1]);
        IF length(w) <= 4 THEN RETURN w; END IF;
        consonants := left(w, 1) || regexp_replace(substr(w, 2), '[AEIOU]', '', 'g');
        RETURN left(CASE WHEN length(consonants) >= 3 THEN consonants ELSE w END, 3);
    END IF;
    RETURN 'D' || did;
END $$;

-- Next code for a prefix, e.g. PROD-112. Safe when two people create at the same moment:
-- the UPSERT locks the counter row until the transaction ends.
CREATE OR REPLACE FUNCTION cos_next_code(p VARCHAR) RETURNS VARCHAR LANGUAGE plpgsql AS $$
DECLARE n INTEGER;
BEGIN
    INSERT INTO cos_code_counter (prefix, next_value) VALUES (p, 2)
    ON CONFLICT (prefix) DO UPDATE SET next_value = cos_code_counter.next_value + 1
    RETURNING next_value - 1 INTO n;
    RETURN p || '-' || n;
END $$;

-- Lenient 'YYYY-MM-DD...' text -> date (the v1 columns are text).
CREATE OR REPLACE FUNCTION cos_text_date(s TEXT) RETURNS DATE LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF s IS NULL OR s !~ '^\d{4}-\d{2}-\d{2}' THEN RETURN NULL; END IF;
    RETURN substr(s, 1, 10)::date;
EXCEPTION WHEN others THEN RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION cos_state_from_status(s TEXT) RETURNS VARCHAR LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE s WHEN 'completed' THEN 'completed'
                  WHEN 'in_progress' THEN 'in_progress'
                  WHEN 'review' THEN 'in_progress'
                  WHEN 'blocked' THEN 'in_progress'
                  ELSE 'not_started' END
$$;
"""


def step3_functions(bind) -> None:
    _ddl(bind, STEP3)


# --------------------------------------------------------------------------- step 4: fill new columns from old ones

def step4_backfill(bind) -> None:
    _ddl(bind, ENGINE_FLAG)  # no triggers exist yet, but be explicit
    _ddl(bind, """
        UPDATE task SET
            owner_id = assigned_to_id,
            dept_id = COALESCE(cos_primary_dept(assigned_to_id), cos_primary_dept(assigned_by_id)),
            state = cos_state_from_status(status::text),
            blocked = (status::text = 'blocked'),
            blocked_reason = CASE WHEN status::text = 'blocked' THEN 'Marked blocked before 2.0' END,
            due_date = cos_text_date(deadline),
            plan_date = cos_text_date(scheduled_date),
            begin_date = cos_text_date(start_date),
            completed_at = CASE WHEN status::text = 'completed' THEN
                COALESCE((cos_text_date(actual_completion_date) + time '12:00') AT TIME ZONE 'Asia/Kolkata',
                         updated_at AT TIME ZONE 'UTC') END,
            estimate_minutes = CASE WHEN estimated_hours IS NOT NULL AND estimated_hours >= 0
                                    THEN LEAST(round(estimated_hours * 60)::int, 100000) END,
            priority_level = CASE
                WHEN ceo_priority IN ('P1', 'P2', 'P3') THEN substr(ceo_priority, 2, 1)::smallint
                WHEN priority::text = 'critical' THEN 1
                WHEN priority::text = 'high' THEN 2
            END
    """)
    # Codes: per prefix, oldest task first, so numbers read in creation order.
    rows = bind.exec_driver_sql(
        "SELECT id, cos_code_prefix(dept_id) FROM task WHERE code IS NULL ORDER BY id"
    ).fetchall()
    counters = dict(bind.exec_driver_sql("SELECT prefix, next_value FROM cos_code_counter").fetchall())
    updates = []
    for task_id, prefix in rows:
        n = counters.get(prefix, 1)
        updates.append({"c": f"{prefix}-{n}", "i": task_id})
        counters[prefix] = n + 1
    if updates:
        bind.execute(sa.text("UPDATE task SET code = :c WHERE id = :i"), updates)
    for prefix, n in counters.items():
        bind.execute(sa.text(
            "INSERT INTO cos_code_counter (prefix, next_value) VALUES (:p, :n) "
            "ON CONFLICT (prefix) DO UPDATE SET next_value = GREATEST(cos_code_counter.next_value, :n)"
        ), {"p": prefix, "n": n})


# --------------------------------------------------------------------------- step 5: indexes

STEP5 = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_task_code ON task (code) WHERE code IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_task_owner_plan ON task (owner_id, plan_date) WHERE NOT COALESCE(is_deleted, false);
CREATE INDEX IF NOT EXISTS ix_task_dept_state ON task (dept_id, state) WHERE NOT COALESCE(is_deleted, false);
CREATE INDEX IF NOT EXISTS ix_task_open_due ON task (due_date)
    WHERE state <> 'completed' AND NOT COALESCE(is_deleted, false);
CREATE INDEX IF NOT EXISTS ix_task_completed_at ON task (completed_at) WHERE completed_at IS NOT NULL;
"""


def step5_indexes(bind) -> None:
    _ddl(bind, STEP5)


# --------------------------------------------------------------------------- step 6: keep v1 and v2 in step

# One trigger keeps the old and new columns in agreement, whichever side wrote:
#   * the engine sets `cos.engine = 1` for its transaction  -> new columns are the truth, old ones follow
#   * anything else (v1 pages, scripts)                     -> old columns are the truth, new ones follow,
#     the version goes up, and an AFTER trigger records an event + pg_notify so live screens update.
STEP6 = r"""
CREATE OR REPLACE FUNCTION cos_task_sync() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    by_engine BOOLEAN := COALESCE(current_setting('cos.engine', true), '') = '1';
    ins BOOLEAN := (TG_OP = 'INSERT');
BEGIN
    IF by_engine THEN
        -- new -> old
        IF ins OR NEW.state IS DISTINCT FROM OLD.state OR NEW.blocked IS DISTINCT FROM OLD.blocked THEN
            -- no cast to the enum type by name: PL/pgSQL converts the text to whatever type
            -- `status` really is (enum locally, possibly varchar on a hand-made table)
            NEW.status := CASE
                WHEN NEW.state = 'completed' THEN 'completed'
                WHEN NEW.blocked THEN 'blocked'
                WHEN NEW.state IN ('in_progress', 'paused') THEN 'in_progress'
                ELSE 'todo' END;
            IF NEW.state = 'completed' THEN NEW.progress := 100; END IF;
        END IF;
        IF ins OR NEW.due_date IS DISTINCT FROM OLD.due_date THEN
            NEW.deadline := to_char(NEW.due_date, 'YYYY-MM-DD');
        END IF;
        IF ins OR NEW.plan_date IS DISTINCT FROM OLD.plan_date THEN
            NEW.scheduled_date := to_char(NEW.plan_date, 'YYYY-MM-DD');
        END IF;
        IF ins OR NEW.begin_date IS DISTINCT FROM OLD.begin_date THEN
            NEW.start_date := to_char(NEW.begin_date, 'YYYY-MM-DD');
        END IF;
        IF ins OR NEW.owner_id IS DISTINCT FROM OLD.owner_id THEN
            NEW.assigned_to_id := NEW.owner_id;
        END IF;
        IF ins OR NEW.completed_at IS DISTINCT FROM OLD.completed_at THEN
            NEW.actual_completion_date := to_char(NEW.completed_at AT TIME ZONE 'Asia/Kolkata', 'YYYY-MM-DD');
        END IF;
        IF ins OR NEW.estimate_minutes IS DISTINCT FROM OLD.estimate_minutes THEN
            NEW.estimated_hours := NEW.estimate_minutes / 60.0;
        END IF;
    ELSE
        -- old -> new
        IF ins OR NEW.status IS DISTINCT FROM OLD.status THEN
            NEW.state := cos_state_from_status(NEW.status::text);
            NEW.blocked := (NEW.status::text = 'blocked');
            IF NEW.blocked AND NOT ins AND NOT COALESCE(OLD.blocked, false) THEN
                NEW.blocked_at := now();
                NEW.blocked_reason := COALESCE(NEW.blocked_reason, 'Marked blocked on the old page');
            ELSIF NOT NEW.blocked THEN
                NEW.blocked_reason := NULL; NEW.blocked_at := NULL;
            END IF;
            IF NEW.state = 'completed' THEN
                NEW.completed_at := COALESCE(NEW.completed_at, now());
            ELSE
                NEW.completed_at := NULL;
            END IF;
        END IF;
        IF ins OR NEW.deadline IS DISTINCT FROM OLD.deadline THEN NEW.due_date := cos_text_date(NEW.deadline); END IF;
        IF ins OR NEW.scheduled_date IS DISTINCT FROM OLD.scheduled_date THEN NEW.plan_date := cos_text_date(NEW.scheduled_date); END IF;
        IF ins OR NEW.start_date IS DISTINCT FROM OLD.start_date THEN NEW.begin_date := cos_text_date(NEW.start_date); END IF;
        IF ins OR NEW.assigned_to_id IS DISTINCT FROM OLD.assigned_to_id THEN NEW.owner_id := NEW.assigned_to_id; END IF;
        IF ins OR NEW.estimated_hours IS DISTINCT FROM OLD.estimated_hours THEN
            NEW.estimate_minutes := CASE WHEN NEW.estimated_hours >= 0
                                         THEN LEAST(round(NEW.estimated_hours * 60)::int, 100000) END;
        END IF;
        IF ins AND NEW.priority_level IS NULL THEN
            NEW.priority_level := CASE
                WHEN NEW.ceo_priority IN ('P1', 'P2', 'P3') THEN substr(NEW.ceo_priority, 2, 1)::smallint
                WHEN NEW.priority::text = 'critical' THEN 1
                WHEN NEW.priority::text = 'high' THEN 2 END;
        END IF;
        IF NOT ins AND (
               NEW.title IS DISTINCT FROM OLD.title OR NEW.description IS DISTINCT FROM OLD.description
            OR NEW.status IS DISTINCT FROM OLD.status OR NEW.deadline IS DISTINCT FROM OLD.deadline
            OR NEW.scheduled_date IS DISTINCT FROM OLD.scheduled_date OR NEW.start_date IS DISTINCT FROM OLD.start_date
            OR NEW.assigned_to_id IS DISTINCT FROM OLD.assigned_to_id OR NEW.estimated_hours IS DISTINCT FROM OLD.estimated_hours
            OR NEW.priority IS DISTINCT FROM OLD.priority OR NEW.ceo_priority IS DISTINCT FROM OLD.ceo_priority
            OR NEW.is_deleted IS DISTINCT FROM OLD.is_deleted OR NEW.parent_id IS DISTINCT FROM OLD.parent_id
            OR NEW.progress IS DISTINCT FROM OLD.progress OR NEW.is_pinned IS DISTINCT FROM OLD.is_pinned) THEN
            NEW.version := COALESCE(OLD.version, 1) + 1;
        END IF;
    END IF;

    -- both sides: the department follows the owner; every task gets a code
    IF ins OR NEW.owner_id IS DISTINCT FROM OLD.owner_id THEN
        NEW.dept_id := COALESCE(cos_primary_dept(NEW.owner_id), NEW.dept_id, cos_primary_dept(NEW.assigned_by_id));
    END IF;
    IF NEW.code IS NULL THEN
        NEW.code := cos_next_code(cos_code_prefix(NEW.dept_id));
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS trg_cos_task_sync ON task;
CREATE TRIGGER trg_cos_task_sync BEFORE INSERT OR UPDATE ON task
    FOR EACH ROW EXECUTE FUNCTION cos_task_sync();

-- Changes made outside the engine still reach every screen.
CREATE OR REPLACE FUNCTION cos_task_v1_event() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    eid BIGINT;
    kind VARCHAR;
BEGIN
    IF COALESCE(current_setting('cos.engine', true), '') = '1' THEN RETURN NULL; END IF;
    IF TG_OP = 'UPDATE' AND NEW.version IS NOT DISTINCT FROM OLD.version THEN RETURN NULL; END IF;
    kind := CASE WHEN TG_OP = 'INSERT' THEN 'task.created'
                 WHEN COALESCE(NEW.is_deleted, false) AND NOT COALESCE(OLD.is_deleted, false) THEN 'task.deleted'
                 ELSE 'task.updated' END;
    INSERT INTO cos_event (org_id, type, entity_type, entity_id, scope_depts, scope_users, source, data)
    VALUES (
        NEW.org_id, kind, 'task', NEW.id,
        ARRAY(SELECT DISTINCT x FROM unnest(ARRAY[NEW.dept_id,
              CASE WHEN TG_OP = 'UPDATE' THEN OLD.dept_id END]) x WHERE x IS NOT NULL),
        ARRAY(SELECT DISTINCT x FROM unnest(ARRAY[NEW.owner_id, NEW.assigned_by_id,
              CASE WHEN TG_OP = 'UPDATE' THEN OLD.owner_id END]) x WHERE x IS NOT NULL),
        'v1', '{}'::jsonb)
    RETURNING id INTO eid;
    PERFORM pg_notify('cos_events', eid::text);
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS trg_cos_task_v1_event ON task;
CREATE TRIGGER trg_cos_task_v1_event AFTER INSERT OR UPDATE ON task
    FOR EACH ROW EXECUTE FUNCTION cos_task_v1_event();
"""


def step6_sync_triggers(bind) -> None:
    _ddl(bind, STEP6)


# --------------------------------------------------------------------------- step 7: priorities, privacy, sign-in, live runway

# Sir's priority reuses v1's own columns (ceo_priority / ceo_priority_set_at / ceo_priority_set_by_id),
# so the old pages and the new engine agree on "Sir set this" without a second copy of the fact.
#   priority_level        P1..P3 whoever set it (Sir, or an HOD on their department)
#   ceo_priority          'P1'..'P3' only when a director set it: the task is locked to that priority
#   priority_from         the task it was inherited from (subtasks follow their parent's priority)
#   priority_ack_at       when the owner said "got it"; cleared whenever the priority changes
STEP7_COLUMNS = [
    ("is_private", "BOOLEAN NOT NULL DEFAULT false"),
    ("priority_note", "TEXT"),
    ("priority_from", "INTEGER REFERENCES task(id)"),
    ("priority_ack_at", "TIMESTAMPTZ"),
]

STEP7 = r"""
CREATE INDEX IF NOT EXISTS ix_task_priority ON task (priority_level, state)
    WHERE priority_level IS NOT NULL AND NOT COALESCE(is_deleted, false);
CREATE INDEX IF NOT EXISTS ix_task_parent ON task (parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_cos_event_actor_at ON cos_event (actor_id, at) WHERE actor_id IS NOT NULL;

-- v1 pages that set or clear ceo_priority move the engine's priority with it
CREATE OR REPLACE FUNCTION cos_task_priority_v1() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF COALESCE(current_setting('cos.engine', true), '') = '1' THEN RETURN NEW; END IF;
    IF NEW.ceo_priority IS DISTINCT FROM OLD.ceo_priority THEN
        IF NEW.ceo_priority IN ('P1', 'P2', 'P3') THEN
            NEW.priority_level := substr(NEW.ceo_priority, 2, 1)::smallint;
        ELSIF OLD.ceo_priority IN ('P1', 'P2', 'P3') THEN
            NEW.priority_level := NULL;
        END IF;
        NEW.priority_from := NULL;
        NEW.priority_ack_at := NULL;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_cos_task_priority_v1 ON task;
CREATE TRIGGER trg_cos_task_priority_v1 BEFORE UPDATE ON task
    FOR EACH ROW EXECUTE FUNCTION cos_task_priority_v1();

-- sign-in: every token names a session row, so signing out (or a password change) really ends it
CREATE TABLE IF NOT EXISTS cos_auth_session (
    id            BIGSERIAL PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES "user"(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at    TIMESTAMPTZ NOT NULL,
    revoked_at    TIMESTAMPTZ,
    ip            VARCHAR(64),
    user_agent    VARCHAR(300)
);
CREATE INDEX IF NOT EXISTS ix_cos_auth_session_user ON cos_auth_session (user_id) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS cos_login_attempt (
    id     BIGSERIAL PRIMARY KEY,
    email  VARCHAR(255) NOT NULL,
    ip     VARCHAR(64),
    at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    ok     BOOLEAN NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_cos_login_attempt_email ON cos_login_attempt (email, at);
CREATE INDEX IF NOT EXISTS ix_cos_login_attempt_ip ON cos_login_attempt (ip, at);

CREATE TABLE IF NOT EXISTS cos_user_auth (
    user_id              INTEGER PRIMARY KEY REFERENCES "user"(id),
    must_change          BOOLEAN NOT NULL DEFAULT false,
    password_changed_at  TIMESTAMPTZ
);

-- Runway: any write to its tables (old page or new) becomes ONE live event per transaction,
-- visible only to whoever policy.can_see_runway allows.
CREATE OR REPLACE FUNCTION cos_runway_changed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    eid BIGINT;
BEGIN
    IF COALESCE(current_setting('cos.runway_evt', true), '') = '1' THEN RETURN NULL; END IF;
    PERFORM set_config('cos.runway_evt', '1', true);
    INSERT INTO cos_event (type, entity_type, entity_id, actor_id, scope_all, source, data)
    VALUES ('runway.changed', 'runway', 0, NULLIF(current_setting('cos.actor', true), '')::int, false,
            CASE WHEN COALESCE(current_setting('cos.engine', true), '') = '1' THEN 'v2' ELSE 'v1' END,
            jsonb_build_object('table', TG_TABLE_NAME))
    RETURNING id INTO eid;
    PERFORM pg_notify('cos_events', eid::text);
    RETURN NULL;
END $$;
"""

RUNWAY_TABLES = ["cos_fin_settings", "cos_fin_category", "cos_fin_expense", "cos_fin_expense_month",
                 "cos_fin_product", "cos_fin_product_client", "cos_fin_product_figure", "cos_fin_product_month",
                 "cos_fin_product_receipt", "cos_fin_capital", "cos_fin_bank_check"]


def step7_priorities_auth_runway(bind) -> None:
    have = _cols(bind, "task")
    for name, ddl in STEP7_COLUMNS:
        if name not in have:
            _ddl(bind, f"ALTER TABLE task ADD COLUMN {name} {ddl}")
    _ddl(bind, STEP7)
    for table in RUNWAY_TABLES:
        if bind.exec_driver_sql(f"SELECT to_regclass('{table}')").scalar() is None:
            continue
        _ddl(bind, f"""
            DROP TRIGGER IF EXISTS trg_{table}_live ON {table};
            CREATE TRIGGER trg_{table}_live AFTER INSERT OR UPDATE OR DELETE ON {table}
                FOR EACH STATEMENT EXECUTE FUNCTION cos_runway_changed();
        """)


# --------------------------------------------------------------------------- step 8: path codes, time slots, objective priorities

# Codes: a task's `code` becomes a fixed internal key (T<id>) that never changes, used in links and URLs.
# What people see and type is `path_code`, the old app's PROD-1.2.3 (department-objective[.sub].task[.subtask]).
# A path code moves with the task (re-linking it to another objective gives it a new one), which is
# exactly why it can't be the key. Tasks not under an objective have no path code, as on main.
#
# Subtasks get a stored `child_seq` from their parent's counter, so removing one no longer renumbers
# its siblings (main numbered them by position). Existing subtasks keep the numbers main shows today.
#
# Time slots: plan_start / plan_end (TIME) next to plan_date. They mirror v1's scheduled_start_time /
# scheduled_end_time strings both ways. Tasks with the same owner, day, start and end are one block.
#
# Objective priority: Sir's P1-P3 on an objective (cos_objective.priority, set on main's Departments
# page or here) flows to every task under it, and to their subtasks. A sub-objective's own mark beats
# its parent's. A mark made on a task itself always wins; the objective only fills blanks, and clearing
# it removes only what it put there (priority_from_objective).
STEP8_COLUMNS = [
    ("path_code", "VARCHAR(40)"),
    ("child_seq", "INTEGER"),
    ("next_sub_seq", "INTEGER NOT NULL DEFAULT 1"),
    ("objective_id", "INTEGER REFERENCES cos_objective(id)"),
    ("plan_start", "TIME"),
    ("plan_end", "TIME"),
    ("priority_from_objective", "INTEGER REFERENCES cos_objective(id)"),
]

STEP8 = r"""
CREATE INDEX IF NOT EXISTS ix_task_path_code ON task (upper(path_code)) WHERE path_code IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_task_objective ON task (objective_id) WHERE objective_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_task_owner_slot ON task (owner_id, plan_date, plan_start)
    WHERE plan_start IS NOT NULL AND NOT COALESCE(is_deleted, false);
CREATE INDEX IF NOT EXISTS ix_cos_objective_parent ON cos_objective (parent_id) WHERE parent_id IS NOT NULL;

-- the internal key: set before the sync trigger (trigger names fire in alphabetical order)
CREATE OR REPLACE FUNCTION cos_task_key() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.code IS NULL THEN NEW.code := 'T' || NEW.id; END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_cos_task_key ON task;
CREATE TRIGGER trg_cos_task_key BEFORE INSERT ON task FOR EACH ROW EXECUTE FUNCTION cos_task_key();

-- PROD-1 or PROD-1.2 (main allows one level of sub-objective)
CREATE OR REPLACE FUNCTION cos_objective_code(oid INTEGER) RETURNS VARCHAR LANGUAGE sql STABLE AS $$
    SELECT cos_code_prefix(o.department_id) || '-' ||
           CASE WHEN p.id IS NULL THEN o.seq::text ELSE p.seq::text || '.' || o.seq::text END
    FROM cos_objective o LEFT JOIN cos_objective p ON p.id = o.parent_id
    WHERE o.id = oid
$$;

-- a subtask takes the next number from its parent, once
CREATE OR REPLACE FUNCTION cos_task_child_seq() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.parent_id IS NULL THEN
        NEW.child_seq := NULL;
    ELSIF TG_OP = 'INSERT' OR NEW.parent_id IS DISTINCT FROM OLD.parent_id THEN
        UPDATE task SET next_sub_seq = next_sub_seq + 1 WHERE id = NEW.parent_id
        RETURNING next_sub_seq - 1 INTO NEW.child_seq;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_cos_task_child ON task;
CREATE TRIGGER trg_cos_task_child BEFORE INSERT OR UPDATE OF parent_id ON task
    FOR EACH ROW EXECUTE FUNCTION cos_task_child_seq();

-- time slots <-> v1's "HH:MM" strings
CREATE OR REPLACE FUNCTION cos_hhmm(s VARCHAR) RETURNS TIME LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN s ~ '^\s*([01]?\d|2[0-3]):[0-5]\d' THEN substring(s from '([0-2]?\d:[0-5]\d)')::time END
$$;
CREATE OR REPLACE FUNCTION cos_task_slot_sync() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.plan_start IS NOT NULL THEN
            NEW.scheduled_start_time := to_char(NEW.plan_start, 'HH24:MI');
            NEW.scheduled_end_time := to_char(NEW.plan_end, 'HH24:MI');
        ELSE
            NEW.plan_start := cos_hhmm(NEW.scheduled_start_time);
            NEW.plan_end := cos_hhmm(NEW.scheduled_end_time);
        END IF;
    ELSIF NEW.plan_start IS DISTINCT FROM OLD.plan_start OR NEW.plan_end IS DISTINCT FROM OLD.plan_end THEN
        NEW.scheduled_start_time := to_char(NEW.plan_start, 'HH24:MI');
        NEW.scheduled_end_time := to_char(NEW.plan_end, 'HH24:MI');
    ELSIF NEW.scheduled_start_time IS DISTINCT FROM OLD.scheduled_start_time
       OR NEW.scheduled_end_time IS DISTINCT FROM OLD.scheduled_end_time THEN
        NEW.plan_start := cos_hhmm(NEW.scheduled_start_time);
        NEW.plan_end := cos_hhmm(NEW.scheduled_end_time);
        IF COALESCE(current_setting('cos.engine', true), '') <> '1' THEN
            NEW.version := COALESCE(OLD.version, 1) + 1;   -- an old-page slot change shows up live
        END IF;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_cos_task_slot ON task;
CREATE TRIGGER trg_cos_task_slot BEFORE INSERT OR UPDATE ON task
    FOR EACH ROW EXECUTE FUNCTION cos_task_slot_sync();

-- objective marks fill blanks on tasks; returns the tasks it changed
CREATE OR REPLACE FUNCTION cos_apply_objective_priority(ids INTEGER[]) RETURNS INTEGER[] LANGUAGE plpgsql AS $$
DECLARE
    r RECORD;
    changed INTEGER[] := '{}';
BEGIN
    FOR r IN
        SELECT t.id, t.state, t.priority_level, t.priority_from_objective, t.ceo_priority,
               src.oid, src.prio, src.set_at, src.set_by
        FROM task t
        LEFT JOIN LATERAL (
            SELECT CASE WHEN o.priority IN ('P1','P2','P3') THEN o.id ELSE p.id END AS oid,
                   CASE WHEN o.priority IN ('P1','P2','P3') THEN o.priority ELSE p.priority END AS prio,
                   CASE WHEN o.priority IN ('P1','P2','P3') THEN o.priority_set_at ELSE p.priority_set_at END AS set_at,
                   CASE WHEN o.priority IN ('P1','P2','P3') THEN o.priority_set_by_id ELSE p.priority_set_by_id END AS set_by
            FROM cos_objective o
            LEFT JOIN cos_objective p ON p.id = o.parent_id AND p.priority IN ('P1','P2','P3')
                                     AND NOT COALESCE(p.is_deleted, false)
            WHERE o.id = t.objective_id AND NOT COALESCE(o.is_deleted, false)
        ) src ON true
        WHERE t.id = ANY(ids) AND NOT COALESCE(t.is_deleted, false)
    LOOP
        -- a mark made on the task, or flowing from its parent task, wins
        CONTINUE WHEN r.priority_level IS NOT NULL AND r.priority_from_objective IS NULL;
        IF r.prio IN ('P1','P2','P3') AND r.state <> 'completed' THEN
            IF r.priority_from_objective IS DISTINCT FROM r.oid OR r.ceo_priority IS DISTINCT FROM r.prio THEN
                UPDATE task SET priority_level = substr(r.prio, 2, 1)::smallint, ceo_priority = r.prio,
                       ceo_priority_set_at = r.set_at, ceo_priority_set_by_id = r.set_by,
                       priority_from = NULL, priority_from_objective = r.oid, priority_ack_at = NULL,
                       priority_note = NULL, version = COALESCE(version, 1) + 1
                WHERE id = r.id;
                changed := changed || r.id;
            END IF;
        ELSIF r.priority_from_objective IS NOT NULL THEN
            UPDATE task SET priority_level = NULL, ceo_priority = NULL, ceo_priority_set_at = NULL,
                   ceo_priority_set_by_id = NULL, priority_from_objective = NULL, priority_ack_at = NULL,
                   version = COALESCE(version, 1) + 1
            WHERE id = r.id;
            changed := changed || r.id;
        END IF;
    END LOOP;
    RETURN changed;
END $$;

-- recompute path code + objective for a task and everything under it, top-down
CREATE OR REPLACE FUNCTION cos_refresh_task_paths(root INTEGER) RETURNS INTEGER[] LANGUAGE plpgsql AS $$
DECLARE
    r RECORD;
    newpath VARCHAR;
    newobj INTEGER;
    ids INTEGER[] := '{}';
BEGIN
    FOR r IN
        WITH RECURSIVE tree AS (
            SELECT id, 0 AS depth FROM task WHERE id = root
            UNION ALL
            SELECT c.id, tree.depth + 1 FROM task c JOIN tree ON c.parent_id = tree.id WHERE tree.depth < 20
        )
        SELECT t.id, t.parent_id, t.child_seq, t.path_code, t.objective_id
        FROM tree JOIN task t ON t.id = tree.id ORDER BY tree.depth, t.id
    LOOP
        newpath := NULL;
        newobj := NULL;
        SELECT cos_objective_code(l.objective_id) || '.' || l.seq, l.objective_id INTO newpath, newobj
        FROM cos_objective_task l JOIN cos_objective o ON o.id = l.objective_id
        WHERE l.task_id = r.id AND NOT COALESCE(l.is_deleted, false) AND NOT COALESCE(o.is_deleted, false)
        LIMIT 1;
        IF newobj IS NULL AND r.parent_id IS NOT NULL THEN
            SELECT CASE WHEN pt.path_code IS NOT NULL AND r.child_seq IS NOT NULL
                        THEN pt.path_code || '.' || r.child_seq END, pt.objective_id
            INTO newpath, newobj FROM task pt WHERE pt.id = r.parent_id;
        END IF;
        IF newpath IS DISTINCT FROM r.path_code OR newobj IS DISTINCT FROM r.objective_id THEN
            UPDATE task SET path_code = newpath, objective_id = newobj WHERE id = r.id;
        END IF;
        ids := ids || r.id;
    END LOOP;
    PERFORM cos_apply_objective_priority(ids);
    RETURN ids;
END $$;

CREATE OR REPLACE FUNCTION cos_task_paths_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.parent_id IS NULL THEN RETURN NULL; END IF;
    PERFORM cos_refresh_task_paths(NEW.id);
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_cos_task_paths ON task;
CREATE TRIGGER trg_cos_task_paths AFTER INSERT OR UPDATE OF parent_id ON task
    FOR EACH ROW EXECUTE FUNCTION cos_task_paths_trg();

-- linking / unlinking a task to an objective (main's pages or the engine)
CREATE OR REPLACE FUNCTION cos_objective_link_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN PERFORM cos_refresh_task_paths(OLD.task_id); END IF;
    IF TG_OP <> 'DELETE' AND (TG_OP = 'INSERT' OR NEW.task_id IS DISTINCT FROM OLD.task_id) THEN
        PERFORM cos_refresh_task_paths(NEW.task_id);
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_cos_objective_link ON cos_objective_task;
CREATE TRIGGER trg_cos_objective_link AFTER INSERT OR UPDATE OR DELETE ON cos_objective_task
    FOR EACH ROW EXECUTE FUNCTION cos_objective_link_trg();

-- an objective's priority, place or number changed: its tasks follow
CREATE OR REPLACE FUNCTION cos_objective_changed_trg() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    ids INTEGER[];
BEGIN
    IF NEW.seq IS DISTINCT FROM OLD.seq OR NEW.parent_id IS DISTINCT FROM OLD.parent_id
       OR NEW.department_id IS DISTINCT FROM OLD.department_id OR NEW.is_deleted IS DISTINCT FROM OLD.is_deleted THEN
        PERFORM cos_refresh_task_paths(l.task_id)
        FROM cos_objective_task l JOIN cos_objective o ON o.id = l.objective_id
        WHERE (o.id = NEW.id OR o.parent_id = NEW.id) AND NOT COALESCE(l.is_deleted, false);
    END IF;
    IF NEW.priority IS DISTINCT FROM OLD.priority OR NEW.parent_id IS DISTINCT FROM OLD.parent_id
       OR NEW.is_deleted IS DISTINCT FROM OLD.is_deleted THEN
        SELECT array_agg(t.id) INTO ids FROM task t
        WHERE t.objective_id IN (SELECT id FROM cos_objective WHERE id = NEW.id OR parent_id = NEW.id)
          AND NOT COALESCE(t.is_deleted, false);
        IF ids IS NOT NULL THEN PERFORM cos_apply_objective_priority(ids); END IF;
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_cos_objective_changed ON cos_objective;
CREATE TRIGGER trg_cos_objective_changed AFTER UPDATE ON cos_objective
    FOR EACH ROW EXECUTE FUNCTION cos_objective_changed_trg();

-- a department's short code changed: every code under it changes
CREATE OR REPLACE FUNCTION cos_department_code_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.short_code IS DISTINCT FROM OLD.short_code OR NEW.name IS DISTINCT FROM OLD.name THEN
        PERFORM cos_refresh_task_paths(l.task_id)
        FROM cos_objective_task l JOIN cos_objective o ON o.id = l.objective_id
        WHERE o.department_id = NEW.id AND NOT COALESCE(l.is_deleted, false);
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_cos_department_code ON cos_department;
CREATE TRIGGER trg_cos_department_code AFTER UPDATE ON cos_department
    FOR EACH ROW EXECUTE FUNCTION cos_department_code_trg();
"""


def step8_paths_slots_objectives(bind) -> None:
    have = _cols(bind, "task")
    for name, ddl in STEP8_COLUMNS:
        if name not in have:
            _ddl(bind, f"ALTER TABLE task ADD COLUMN {name} {ddl}")
    _ddl(bind, ENGINE_FLAG)  # a backfill, not news: no live events for it
    # subtask numbers exactly as main shows them today: position among live siblings by id, removed ones after
    _ddl(bind, """
        UPDATE task c SET child_seq = x.rn
        FROM (SELECT id, row_number() OVER (PARTITION BY parent_id ORDER BY COALESCE(is_deleted, false), id) AS rn
              FROM task WHERE parent_id IS NOT NULL) x
        WHERE c.id = x.id;
        UPDATE task p SET next_sub_seq = x.n + 1
        FROM (SELECT parent_id, max(child_seq) AS n FROM task WHERE parent_id IS NOT NULL GROUP BY parent_id) x
        WHERE p.id = x.parent_id;
    """)
    _ddl(bind, STEP8)
    _ddl(bind, """
        UPDATE task SET plan_start = cos_hhmm(scheduled_start_time), plan_end = cos_hhmm(scheduled_end_time)
        WHERE scheduled_start_time IS NOT NULL OR scheduled_end_time IS NOT NULL;
        UPDATE task SET code = 'T' || id WHERE code IS DISTINCT FROM 'T' || id;
        SELECT cos_refresh_task_paths(l.task_id) FROM cos_objective_task l
        JOIN task t ON t.id = l.task_id
        WHERE NOT COALESCE(l.is_deleted, false) ORDER BY t.parent_id NULLS FIRST, l.task_id;
    """)
    _ddl(bind, "SELECT set_config('cos.engine', '', true)")


# --------------------------------------------------------------------------- runner

STEPS = [
    (1, "engine tables", step1_tables),
    (2, "task columns", step2_task_columns),
    (3, "shared functions", step3_functions),
    (4, "backfill task columns and codes", step4_backfill),
    (5, "task indexes", step5_indexes),
    (6, "v1/v2 sync triggers", step6_sync_triggers),
    (7, "priorities, privacy, sign-in, live runway", step7_priorities_auth_runway),
    (8, "path codes, time slots, objective priorities", step8_paths_slots_objectives),
]


def apply(bind) -> list[str]:
    """Run pending steps inside the caller's transaction. Returns the names applied."""
    if bind.dialect.name != "postgresql":
        raise RuntimeError("The Chief of Staff 2.0 engine needs PostgreSQL")
    bind.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": ADVISORY_LOCK})
    _ddl(bind, """
        CREATE TABLE IF NOT EXISTS cos2_schema (
            step INTEGER PRIMARY KEY, name VARCHAR NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())
    """)
    done = {r[0] for r in bind.exec_driver_sql("SELECT step FROM cos2_schema").fetchall()}
    applied = []
    for number, name, fn in STEPS:
        if number in done:
            continue
        fn(bind)
        bind.execute(sa.text("INSERT INTO cos2_schema (step, name) VALUES (:s, :n)"), {"s": number, "n": name})
        applied.append(f"{number}. {name}")
    return applied


def latest_step() -> int:
    return STEPS[-1][0]

