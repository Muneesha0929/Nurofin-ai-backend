"""A clean local demo of Chief of Staff 2.0 for reviews: made-up people, a realistic day.

    COS_DEMO_DATABASE_URL=postgresql://postgres@127.0.0.1:5499/cos2_demo \
        ../Nurofin-ai-backend/.venv/bin/python -m tests.engine.demo_seed

Recreates the database named in COS_DEMO_DATABASE_URL (it must contain "demo"), builds the schema,
and goes through the engine for tasks, priorities and messages, so everything looks exactly as it
would in use. Never point it at a real database. Every demo account's password is DEMO_PASSWORD.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone

URL = os.environ.get("COS_DEMO_DATABASE_URL", "postgresql://postgres@127.0.0.1:5499/cos2_demo")
assert "demo" in URL.rsplit("/", 1)[-1], "COS_DEMO_DATABASE_URL must name a *demo* database"
os.environ["DATABASE_URL"] = URL

import psycopg  # noqa: E402
import sqlalchemy as sa  # noqa: E402

DEMO_PASSWORD = "demo-pass-2026"
PEOPLE = [  # name, email, role, department, leads it
    ("Vikram Rao", "sir@demo.local", "ceo", None, False),
    ("Meera Iyer", "meera@demo.local", "manager", "Product", True),
    ("Arjun Menon", "arjun@demo.local", "employee", "Product", False),
    ("Kavya Nair", "kavya@demo.local", "employee", "Product", False),
    ("Rahul Verma", "rahul@demo.local", "manager", "Operations", True),
    ("Divya Shah", "divya@demo.local", "employee", "Operations", False),
    ("Sanjay Pillai", "sanjay@demo.local", "manager", "Business Development", True),
    ("Nisha Reddy", "nisha@demo.local", "employee", "Business Development", False),
]
DEPTS = {"Product": "PROD", "Operations": "OPS", "Business Development": "BD"}


def recreate():
    base, name = URL.rsplit("/", 1)
    with psycopg.connect(f"{base}/postgres", autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{name}" ENCODING \'UTF8\' TEMPLATE template0')


async def main():
    recreate()
    import app.models  # noqa: F401  registers every table
    from app.core.security import get_password_hash
    from app.db.base_class import Base
    from app.db.session import SessionLocal, engine
    from app.engine import clock, messages, policy, runtime, tasks

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await runtime.apply_schema(engine)
    assert runtime.state["ready"], runtime.state["error"]

    ids, dept_ids = {}, {}
    async with engine.begin() as conn:
        pw = get_password_hash(DEMO_PASSWORD)
        for name, email, role, _, _ in PEOPLE:
            ids[name] = (await conn.execute(sa.text(
                'INSERT INTO "user" (full_name, username, email, hashed_password, role, is_active, is_deleted, created_at, updated_at) '
                "VALUES (:n, :u, :e, :p, :r, true, false, now(), now()) RETURNING id"),
                {"n": name, "u": email.split("@")[0], "e": email, "p": pw, "r": role})).scalar()
        for dname, code in DEPTS.items():
            hod = next(n for n, _, _, d, lead in PEOPLE if d == dname and lead)
            dept_ids[dname] = (await conn.execute(sa.text(
                "INSERT INTO cos_department (name, short_code, hod_id, created_at, updated_at, is_deleted) "
                "VALUES (:n, :c, :h, now(), now(), false) RETURNING id"), {"n": dname, "c": code, "h": ids[hod]})).scalar()
            for n, _, _, d, _ in PEOPLE:
                if d == dname:
                    await conn.execute(sa.text("INSERT INTO cos_department_member (department_id, user_id) VALUES (:d, :u)"),
                                       {"d": dept_ids[dname], "u": ids[n]})

    # this quarter's objectives, numbered like main does (PROD-1, PROD-1.1, ...)
    from app.engine.reads import _quarter
    fy, qn = _quarter(clock.today())
    objective = {}
    async with engine.begin() as conn:
        async def obj(key, dept, title, owner, parent=None):
            if parent:
                seq = (await conn.execute(sa.text("UPDATE cos_objective SET next_child_seq = next_child_seq + 1 WHERE id = :p RETURNING next_child_seq - 1"), {"p": objective[parent]})).scalar()
            else:
                seq = 1 + ((await conn.execute(sa.text("SELECT count(*) FROM cos_objective WHERE department_id = :d AND parent_id IS NULL"), {"d": dept_ids[dept]})).scalar() or 0)
            objective[key] = (await conn.execute(sa.text(
                "INSERT INTO cos_objective (department_id, fiscal_year, quarter_number, parent_id, title, owner_id, seq, next_child_seq, "
                "status, progress, progress_manual, sort_order, created_at, updated_at, is_deleted) "
                "VALUES (:d, :fy, :q, :p, :t, :o, :s, 1, 'in_progress', 0, false, 0, now(), now(), false) RETURNING id"),
                {"d": dept_ids[dept], "fy": fy, "q": qn, "p": objective.get(parent), "t": title, "o": ids[owner], "s": seq})).scalar()
        await obj("demo", "Product", "Payout dashboard v2 for the client demo", "Meera Iyer")
        await obj("bank", "Product", "Bank status in the dashboard", "Arjun Menon", parent="demo")
        await obj("security", "Product", "Security hardening before the audit", "Meera Iyer")
        await obj("close", "Operations", "A clean monthly close", "Rahul Verma")
        await obj("pilots", "Business Development", "Three pilots signed", "Sanjay Pillai")

    async def actor(name):
        async with SessionLocal() as db:
            return await policy.load_actor(db, ids[name])

    today = clock.today()
    T = {}

    async def add(who, title, by=None, **kw):
        async with SessionLocal() as db:
            data = {"title": title, "owner_id": ids[who], "plan_date": kw.pop("plan", today), **kw}
            t = await tasks.create(db, await actor(by or who), data)
            T[title] = t["code"]
            return t["code"]

    # Product
    launch = await add("Meera Iyer", "Payout dashboard v2 ready for the client demo", by="Vikram Rao", objective_id=objective["demo"],
                       due_date=today + timedelta(days=3), estimate_minutes=600, plan_start="09:30", plan_end="11:00")
    await add("Arjun Menon", "Wire the bank status webhook into the dashboard", objective_id=objective["bank"], estimate_minutes=240,
              plan_start="10:00", plan_end="12:00")
    await add("Kavya Nair", "Design the failed-payout drawer", parent_code=launch, estimate_minutes=180, plan_start="10:00", plan_end="12:30")
    await add("Arjun Menon", "Fix CSV export rounding", objective_id=objective["demo"], estimate_minutes=60, plan_start="09:30", plan_end="10:00")
    # three security jobs that belong together: try stacking them in one block
    await add("Arjun Menon", "Rotate the API keys", objective_id=objective["security"], estimate_minutes=30)
    await add("Arjun Menon", "Review the firewall rules", objective_id=objective["security"], estimate_minutes=45)
    await add("Arjun Menon", "Patch nginx on the web servers", objective_id=objective["security"], estimate_minutes=30)
    await add("Kavya Nair", "Usability notes from Monday's call", plan=today + timedelta(days=1), estimate_minutes=45)
    await add("Meera Iyer", "Q1 roadmap draft", plan=None)
    # Operations
    await add("Rahul Verma", "Reconcile yesterday's settlements", objective_id=objective["close"], estimate_minutes=90, plan_start="09:15", plan_end="10:45")
    await add("Divya Shah", "Vendor KYC renewals", estimate_minutes=120, due_date=today - timedelta(days=2))
    await add("Divya Shah", "Update the incident runbook", plan=today + timedelta(days=4), estimate_minutes=60)
    await add("Rahul Verma", "Bank limit increase letter", by="Vikram Rao", estimate_minutes=45)
    # Business development
    await add("Sanjay Pillai", "Proposal for the logistics prospect", by="Vikram Rao", objective_id=objective["pilots"],
              due_date=today + timedelta(days=1), estimate_minutes=180)
    await add("Nisha Reddy", "Follow up on three pilot leads", objective_id=objective["pilots"], estimate_minutes=60)
    await add("Nisha Reddy", "Partner deck refresh", plan=today + timedelta(days=1), estimate_minutes=120)
    await add("Vikram Rao", "Board update for December", due_date=today + timedelta(days=6), estimate_minutes=120)

    # Sir's priorities: P1 on the demo objective reaches every task under it; P2 on security
    async with SessionLocal() as db:
        sir = await actor("Vikram Rao")
        await tasks.set_objective_priority(db, sir, objective["demo"], "P1")
    async with SessionLocal() as db:
        await tasks.set_objective_priority(db, sir, objective["security"], "P2")
    async with SessionLocal() as db:
        await tasks.set_priority(db, sir, T["Proposal for the logistics prospect"], "P1", "Send before their board meets.")
    async with SessionLocal() as db:
        await tasks.set_priority(db, sir, T["Bank limit increase letter"], "P2", None)
    async with SessionLocal() as db:
        await tasks.set_priority(db, await actor("Rahul Verma"), T["Vendor KYC renewals"], "P3", None)
    async with SessionLocal() as db:
        await tasks.acknowledge_priority(db, await actor("Sanjay Pillai"), T["Proposal for the logistics prospect"])

    # the morning so far: finished sessions (ribbons), then who is on what right now
    def at(hh, mm):
        return datetime.combine(today, datetime.min.time(), tzinfo=clock.IST).replace(hour=hh, minute=mm).astimezone(timezone.utc)

    now = clock.now()
    blocks = [
        ("Arjun Menon", "Fix CSV export rounding", (9, 40), (10, 35)),
        ("Kavya Nair", "Design the failed-payout drawer", (10, 0), (12, 10)),
        ("Rahul Verma", "Reconcile yesterday's settlements", (9, 15), (10, 50)),
        ("Divya Shah", "Vendor KYC renewals", (10, 30), (11, 40)),
        ("Sanjay Pillai", "Proposal for the logistics prospect", (9, 50), (11, 30)),
        ("Nisha Reddy", "Follow up on three pilot leads", (11, 0), (11, 45)),
        ("Meera Iyer", "Payout dashboard v2 ready for the client demo", (9, 30), (11, 0)),
    ]
    async with engine.begin() as conn:
        for who, title, a, b in blocks:
            start, end = at(*a), at(*b)
            if start >= now:
                continue
            await conn.execute(sa.text(
                "INSERT INTO cos_work_session (task_id, user_id, started_at, ended_at, source) "
                "SELECT id, :u, :s, :e, 'timer' FROM task WHERE code = :c"),
                {"u": ids[who], "s": start, "e": min(end, now), "c": T[title]})
    for who, title in [("Arjun Menon", "Wire the bank status webhook into the dashboard"),
                       ("Sanjay Pillai", "Proposal for the logistics prospect"),
                       ("Meera Iyer", "Payout dashboard v2 ready for the client demo")]:
        async with SessionLocal() as db:
            await tasks.start(db, await actor(who), T[title])
    async with SessionLocal() as db:
        await tasks.complete(db, await actor("Arjun Menon"), T["Fix CSV export rounding"])
    async with SessionLocal() as db:
        await tasks.block(db, await actor("Divya Shah"), T["Vendor KYC renewals"], "Waiting for two vendors to send signed forms")
    async with SessionLocal() as db:
        await tasks.came_up(db, await actor("Rahul Verma"), title="Bank called about a settlement mismatch",
                            since=min(at(11, 5), now - timedelta(minutes=30)), until=min(at(11, 50), now - timedelta(minutes=5)),
                            move_codes=[T["Bank limit increase letter"]])

    async with SessionLocal() as db:
        await messages.post(db, sir, body="Friday's client demo is the one thing that matters this week. "
                            "If anything blocks the dashboard, tell Meera or me straight away.",
                            to_all=True, dept_ids=[], user_ids=[], important=True)

    # runway: a small made-up plan so the sheet has something to show
    async with engine.begin() as conn:
        m0 = today.replace(day=1)
        start = (m0 - timedelta(days=95)).replace(day=1).strftime("%Y-%m")
        await conn.execute(sa.text("INSERT INTO cos_fin_settings (start_month, buffer_pct, green_months, amber_months) VALUES (:s, 5, 12, 6)"), {"s": start})
        cats = {}
        for i, c in enumerate(["People", "Office", "Tools"]):
            cats[c] = (await conn.execute(sa.text(
                "INSERT INTO cos_fin_category (name, sort_order, is_deleted, created_at, updated_at) VALUES (:n, :o, false, now(), now()) RETURNING id"),
                {"n": c, "o": i})).scalar()
        for cat, name, amt in [("People", "Salaries", 1450000), ("Office", "Rent", 180000), ("Tools", "Cloud and software", 95000)]:
            await conn.execute(sa.text(
                "INSERT INTO cos_fin_expense (category_id, name, how, amount, start_month, raise_pct, is_deleted, created_at, updated_at) "
                "VALUES (:c, :n, 'monthly', :a, :s, 0, false, now(), now())"), {"c": cats[cat], "n": name, "a": amt, "s": start})
        await conn.execute(sa.text(
            "INSERT INTO cos_fin_product (name, tracking, amount, start_month, sort_order, pay_delay, is_deleted, created_at, updated_at) "
            "VALUES ('Payouts platform', 'fixed', 900000, :s, 0, 0, false, now(), now())"), {"s": start})
        await conn.execute(sa.text(
            "INSERT INTO cos_fin_capital (day, amount, note, is_deleted, created_at, updated_at) VALUES (:d, 25000000, 'Seed round', false, now(), now())"),
            {"d": f"{start}-01"})
        await conn.execute(sa.text(
            "INSERT INTO cos_fin_bank_check (day, amount, is_deleted, created_at, updated_at) VALUES (:d, 21800000, false, now(), now())"),
            {"d": today.isoformat()})
    await engine.dispose()
    print(f"Demo ready in {URL.rsplit('/', 1)[-1]}: {len(PEOPLE)} people, {len(T)} tasks. Sign in as sir@demo.local (password: DEMO_PASSWORD in this file).")


if __name__ == "__main__":
    asyncio.run(main())
