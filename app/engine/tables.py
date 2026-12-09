"""Engine tables as SQLAlchemy Core objects, for queries only.

They live in their own MetaData on purpose: `Base.metadata.create_all()` at startup must never
create or guess them. The real definitions (types, checks, indexes) are in `schema.py`.
"""
from sqlalchemy import (
    ARRAY, BigInteger, Boolean, Column, DateTime, Integer, MetaData, String, Table, Text,
)
from sqlalchemy.dialects.postgresql import JSONB

meta = MetaData()

event = Table(
    "cos_event", meta,
    Column("id", BigInteger, primary_key=True),
    Column("org_id", Integer),
    Column("at", DateTime(timezone=True)),
    Column("actor_id", Integer),
    Column("type", String),
    Column("entity_type", String),
    Column("entity_id", BigInteger),
    Column("scope_all", Boolean),
    Column("scope_depts", ARRAY(Integer)),
    Column("scope_users", ARRAY(Integer)),
    Column("source", String),
    Column("data", JSONB),
)

work_session = Table(
    "cos_work_session", meta,
    Column("id", BigInteger, primary_key=True),
    Column("org_id", Integer),
    Column("task_id", Integer),
    Column("user_id", Integer),
    Column("started_at", DateTime(timezone=True)),
    Column("ended_at", DateTime(timezone=True)),
    Column("source", String),
    Column("note", Text),
    Column("created_at", DateTime(timezone=True)),
    Column("is_deleted", Boolean),
)

link = Table(
    "cos_link", meta,
    Column("id", BigInteger, primary_key=True),
    Column("org_id", Integer),
    Column("from_type", String),
    Column("from_id", BigInteger),
    Column("to_type", String),
    Column("to_id", BigInteger),
    Column("kind", String),
    Column("created_by", Integer),
    Column("created_at", DateTime(timezone=True)),
)

user_pin = Table(
    "cos_user_pin", meta,
    Column("user_id", Integer, primary_key=True),
    Column("kind", String, primary_key=True),
    Column("target_id", Integer, primary_key=True),
    Column("created_at", DateTime(timezone=True)),
)

message = Table(
    "cos_message", meta,
    Column("id", BigInteger, primary_key=True),
    Column("org_id", Integer),
    Column("author_id", Integer),
    Column("parent_id", BigInteger),
    Column("task_id", Integer),
    Column("body", Text),
    Column("important", Boolean),
    Column("to_all", Boolean),
    Column("to_depts", ARRAY(Integer)),
    Column("to_users", ARRAY(Integer)),
    Column("created_at", DateTime(timezone=True)),
    Column("is_deleted", Boolean),
)

message_read = Table(
    "cos_message_read", meta,
    Column("message_id", BigInteger, primary_key=True),
    Column("user_id", Integer, primary_key=True),
    Column("read_at", DateTime(timezone=True)),
)
