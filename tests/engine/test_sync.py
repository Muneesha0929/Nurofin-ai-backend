"""Old pages and new screens stay in step, whichever side writes. Old writes still reach live screens."""
import sqlalchemy as sa


async def test_old_page_insert_gets_code_state_and_event(sql, world):
    anu = world["users"]["Anu"]
    t = (await sql("""INSERT INTO task (title, status, assigned_to_id, assigned_by_id, deadline, scheduled_date,
                       estimated_hours, created_at, updated_at, is_deleted)
                      VALUES ('Made on the old page', 'in_progress', :a, :a, '2026-12-20T10:00', '2026-12-09', 1.5,
                              now(), now(), false)
                      RETURNING id, code, state, owner_id, dept_id, due_date, plan_date, estimate_minutes""", a=anu))[0]
    assert t["code"] == f"T{t['id']}" and t["state"] == "in_progress" and t["owner_id"] == anu
    assert str(t["due_date"]) == "2026-12-20" and str(t["plan_date"]) == "2026-12-09" and t["estimate_minutes"] == 90
    ev = await sql("SELECT type, source FROM cos_event WHERE entity_type='task' AND entity_id=:i", i=t["id"])
    assert ev == [{"type": "task.created", "source": "v1"}]


async def test_old_page_update_bumps_version_and_records_event(api, sql):
    t = (await api.anu.post("/tasks", json={"title": "Edited on both"})).json()
    await sql("UPDATE task SET status='completed' WHERE id=:i", i=t["id"])
    row = (await sql("SELECT state, version, completed_at FROM task WHERE id=:i", i=t["id"]))[0]
    assert row["state"] == "completed" and row["version"] == 2 and row["completed_at"] is not None
    # a screen holding version 1 is told someone changed it
    r = await api.anu.patch(f"/tasks/{t['code']}", json={"version": 1, "title": "stale"})
    assert r.status_code == 409
    types = [e["type"] for e in await sql("SELECT type FROM cos_event WHERE entity_id=:i AND entity_type='task' ORDER BY id", i=t["id"])]
    assert types == ["task.created", "task.updated"]


async def test_no_op_old_save_changes_nothing(api, sql):
    t = (await api.anu.post("/tasks", json={"title": "Touched only"})).json()
    await sql("UPDATE task SET updated_at = now() WHERE id=:i", i=t["id"])
    assert (await sql("SELECT version FROM task WHERE id=:i", i=t["id"]))[0]["version"] == 1


async def test_new_screen_writes_reach_old_columns(api, sql):
    t = (await api.anu.post("/tasks", json={"title": "New side", "due_date": "2026-12-31", "plan_date": "2026-12-09",
                                            "estimate_minutes": 30})).json()
    old = (await sql("SELECT status::text AS status, deadline, scheduled_date, assigned_to_id, estimated_hours "
                     "FROM task WHERE id=:i", i=t["id"]))[0]
    assert old == {"status": "todo", "deadline": "2026-12-31", "scheduled_date": "2026-12-09",
                   "assigned_to_id": t["owner"]["id"], "estimated_hours": 0.5}
    await api.anu.post(f"/tasks/{t['code']}/block", json={"reason": "stuck on it"})
    assert (await sql("SELECT status::text AS s FROM task WHERE id=:i", i=t["id"]))[0]["s"] == "blocked"


async def test_event_log_cannot_be_rewritten(db_engine):
    async with db_engine.connect() as conn:
        try:
            await conn.execute(sa.text("UPDATE cos_event SET type = 'x' WHERE id = (SELECT min(id) FROM cos_event)"))
            raise AssertionError("cos_event accepted an UPDATE")
        except sa.exc.DBAPIError as e:
            assert "append-only" in str(e)
        await conn.rollback()


async def test_schema_steps_run_once(db_engine):
    from app.engine import runtime
    await runtime.apply_schema(db_engine)
    assert runtime.state["ready"] and runtime.state["applied"] == []
