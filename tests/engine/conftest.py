"""Chief of Staff 2.0 engine tests run against a REAL, throwaway PostgreSQL database.

    COS_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5499/cos2_test  (default)
    python -m pytest tests/engine -q

The database is dropped and rebuilt on every run: old tables via the models, then the engine's
numbered schema steps, exactly as production starts up. Never point this at a real database.
"""
import os

TEST_URL = os.environ.get("COS_TEST_DATABASE_URL", "postgresql://postgres@127.0.0.1:5499/cos2_test")
assert "test" in TEST_URL.rsplit("/", 1)[-1], "COS_TEST_DATABASE_URL must name a *test* database"
os.environ["DATABASE_URL"] = TEST_URL
os.environ["APP_ENV"] = "test"
os.environ["COS_OPEN_TEAM"] = "false"   # the closed-team rules are the strict ones; open-team tests switch it on

from datetime import datetime  # noqa: E402

import httpx  # noqa: E402
import psycopg  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
import asyncio  # noqa: E402

import sqlalchemy as sa  # noqa: E402

from app.core.security import create_access_token, get_password_hash  # noqa: E402
from app.db.base_class import Base  # noqa: E402
from app.engine import bus as bus_mod  # noqa: E402
from app.engine import clock, runtime  # noqa: E402
import app.models  # noqa: E402,F401  pyflakes: ignore (registers every table)


def _recreate_database() -> None:
    base, name = TEST_URL.rsplit("/", 1)
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}" ENCODING \'UTF8\' TEMPLATE template0')


@pytest_asyncio.fixture(scope="session")
async def db_engine():
    _recreate_database()
    from app.db.session import engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await runtime.apply_schema(engine)
    assert runtime.state["ready"], runtime.state["error"]
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(scope="session")
async def world(db_engine):
    """Two departments and seven people:
        Director (ceo) . Product (PROD): HOD Hari, members Anu, Arun . Business Development: HOD Bala, member Bina
        Olga belongs to no department."""
    async with db_engine.begin() as conn:
        pw = get_password_hash("x")

        async def user(name, role="employee"):
            return (await conn.execute(sa.text(
                'INSERT INTO "user" (full_name, username, email, hashed_password, role, is_active, is_deleted, created_at, updated_at) '
                "VALUES (:n, :u, :e, :p, :r, true, false, now(), now()) RETURNING id"
            ), {"n": name, "u": name.lower(), "e": f"{name.lower()}@test.local", "p": pw, "r": role})).scalar()

        ids = {n: await user(n, r) for n, r in [
            ("Director", "ceo"), ("Hari", "employee"), ("Anu", "employee"), ("Arun", "employee"),
            ("Bala", "manager"), ("Bina", "employee"), ("Olga", "employee")]}

        async def dept(name, code, hod, members):
            did = (await conn.execute(sa.text(
                "INSERT INTO cos_department (name, short_code, hod_id, created_at, updated_at, is_deleted) "
                "VALUES (:n, :c, :h, now(), now(), false) RETURNING id"), {"n": name, "c": code, "h": ids[hod]})).scalar()
            for m in members:
                await conn.execute(sa.text("INSERT INTO cos_department_member (department_id, user_id) VALUES (:d, :u)"),
                                   {"d": did, "u": ids[m]})
            return did

        depts = {"PROD": await dept("Product", "PROD", "Hari", ["Hari", "Anu", "Arun"]),
                 "BD": await dept("Business Development", None, "Bala", ["Bina"])}
    return {"users": ids, "depts": depts}


@pytest_asyncio.fixture(scope="session")
async def client(world):
    from app.main import app
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


class As:
    """`await api.anu.post("/tasks", json=...)` -> calls /api/v2 as Anu."""

    def __init__(self, client, users):
        self._client, self._users = client, users

    def __getattr__(self, name):
        uid = self._users[name.capitalize()]
        token = create_access_token(uid)
        client = self._client

        class Caller:
            id = uid

            async def _go(self, method, path, **kw):
                return await client.request(method, "/api/v2" + path, headers={"Authorization": f"Bearer {token}"}, **kw)

            async def get(self, path, **kw):
                return await self._go("GET", path, **kw)

            async def post(self, path, **kw):
                return await self._go("POST", path, **kw)

            async def patch(self, path, **kw):
                return await self._go("PATCH", path, **kw)

            async def delete(self, path, **kw):
                return await self._go("DELETE", path, **kw)

        return Caller()


@pytest.fixture
def api(client, world):
    return As(client, world["users"])


@pytest.fixture(autouse=True)
def unfreeze():
    yield
    clock.freeze(None)


@pytest_asyncio.fixture
async def sql(db_engine):
    async def run(q, **params):
        async with db_engine.begin() as conn:
            res = await conn.execute(sa.text(q), params)
            try:
                return [dict(r) for r in res.mappings().all()]
            except sa.exc.ResourceClosedError:
                return []
    return run


@pytest_asyncio.fixture(scope="session")
async def live(db_engine):
    from app.db.session import SessionLocal
    b = bus_mod.LiveBus(runtime.conninfo_from(TEST_URL), SessionLocal)
    bus_mod.bus = b
    b.start()
    await asyncio.wait_for(b.connected.wait(), 5)
    yield b
    await b.stop()
    bus_mod.bus = None


def ist(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=clock.IST)
