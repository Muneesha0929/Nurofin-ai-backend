"""The task lifecycle through the real API: every action, its rules, its event."""
from app.engine import clock
from tests.engine.conftest import ist


async def _new(api, who="anu", **extra):
    r = await getattr(api, who).post("/tasks", json={"title": extra.pop("title", "A task"), **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def _events(sql, task_id):
    return [e["type"] for e in await sql("SELECT type FROM cos_event WHERE entity_type='task' AND entity_id=:i ORDER BY id", i=task_id)]


async def test_create_gets_a_department_code_and_owner(api, world):
    t = await _new(api, title="Write the release notes")
    # the key never changes; a task outside any objective has no path code, as on main
    assert t["code"] == f"T{t['id']}" and t["path_code"] is None
    assert t["owner"]["name"] == "Anu" and t["dept"]["name"] == "Product"
    assert t["state"] == "not_started" and t["version"] == 1
    bd = await _new(api, "bina", title="Call a lead")
    assert bd["dept"]["name"] == "Business Development"


async def test_same_client_key_never_makes_two_tasks(api, sql):
    a = await _new(api, title="Retry me", client_key="key-123")
    b = await _new(api, title="Retry me", client_key="key-123")
    assert a["code"] == b["code"]
    assert len(await sql("SELECT id FROM task WHERE idempotency_key='key-123'")) == 1


async def test_start_pause_done_reopen(api, sql):
    clock.freeze(ist(2026, 12, 9, 9))
    t = await _new(api, title="Timer task", plan_date="2026-12-12")
    r = (await api.anu.post(f"/tasks/{t['code']}/start")).json()
    assert r["state"] == "in_progress" and r["running_user_ids"] == [api.anu.id]
    assert r["plan_date"] == "2026-12-09" and r["start_date"] == "2026-12-09"   # starting it pulls it into today
    again = (await api.anu.post(f"/tasks/{t['code']}/start")).json()             # pressing ▶ twice is harmless
    assert again["version"] == r["version"]
    clock.freeze(ist(2026, 12, 9, 10, 30))
    p = (await api.anu.post(f"/tasks/{t['code']}/pause")).json()
    assert p["state"] == "paused" and p["running_user_ids"] == [] and p["taken_minutes"] == 90
    clock.freeze(ist(2026, 12, 9, 11))
    await api.anu.post(f"/tasks/{t['code']}/start")
    clock.freeze(ist(2026, 12, 9, 11, 30))
    d = (await api.anu.post(f"/tasks/{t['code']}/complete")).json()
    assert d["state"] == "completed" and d["taken_minutes"] == 120 and d["running_user_ids"] == []
    assert (await api.anu.post(f"/tasks/{t['code']}/start")).status_code == 422
    o = (await api.anu.post(f"/tasks/{t['code']}/reopen")).json()
    assert o["state"] == "in_progress" and o["completed_at"] is None
    assert await _events(sql, t["id"]) == ["task.created", "task.started", "task.paused", "task.started",
                                           "task.completed", "task.reopened"]
    legacy = (await sql("SELECT status::text AS s, progress FROM task WHERE id=:i", i=t["id"]))[0]
    assert legacy["s"] == "in_progress"


async def test_two_people_saving_the_same_task(api):
    t = await _new(api, title="Contested")
    ok = await api.anu.patch(f"/tasks/{t['code']}", json={"version": t["version"], "title": "Anu's title"})
    assert ok.status_code == 200
    stale = await api.hari.patch(f"/tasks/{t['code']}", json={"version": t["version"], "title": "Hari's title"})
    assert stale.status_code == 409
    err = stale.json()["error"]
    assert err["code"] == "version_conflict" and err["task"]["title"] == "Anu's title"


async def test_pushing_a_task_off_today_needs_a_reason(api):
    clock.freeze(ist(2026, 12, 9, 12))
    t = await _new(api, title="Planned today", plan_date="2026-12-09")
    r = await api.anu.patch(f"/tasks/{t['code']}", json={"version": t["version"], "plan_date": "2026-12-10"})
    assert r.status_code == 422 and r.json()["error"]["field"] == "reason"
    r = await api.anu.patch(f"/tasks/{t['code']}", json={"version": t["version"], "plan_date": "2026-12-10",
                                                          "reason": "Waiting for the bank"})
    moved = r.json()
    assert moved["moved"] == {"from": "2026-12-09", "reason": "Waiting for the bank", "count": 1}
    # planning ahead from Someday is free
    s = await _new(api, title="Someday task")
    assert (await api.anu.patch(f"/tasks/{s['code']}", json={"version": 1, "plan_date": "2026-12-20"})).status_code == 200


async def test_moving_the_expected_date_needs_a_reason(api):
    t = await _new(api, title="Has a due date", due_date="2026-12-15")
    r = await api.anu.patch(f"/tasks/{t['code']}", json={"version": 1, "due_date": "2026-12-18"})
    assert r.status_code == 422
    r = await api.anu.patch(f"/tasks/{t['code']}", json={"version": 1, "due_date": "2026-12-18", "reason": "Scope grew"})
    assert r.status_code == 200 and r.json()["due_date"] == "2026-12-18"


async def test_something_came_up(api, sql):
    clock.freeze(ist(2026, 12, 9, 15))
    a = await _new(api, title="Planned A", plan_date="2026-12-09")
    b = await _new(api, title="Planned B", plan_date="2026-12-09")
    r = await api.anu.post("/came-up", json={
        "title": "Bank called about a failed payout", "since": ist(2026, 12, 9, 14).isoformat(),
        "move_codes": [a["code"], b["code"]], "client_key": "cu-1"})
    assert r.status_code == 201, r.text
    body = r.json()
    cu = body["task"]
    assert cu["came_up"] and cu["state"] == "in_progress" and cu["running_user_ids"] == [api.anu.id]
    assert cu["taken_minutes"] == 60
    assert all(m["plan_date"] == "2026-12-10" and m["moved"]["reason"] == f"Moved for: {cu['title']}"
               for m in body["moved"])
    # retried request: same task, nothing moved twice
    again = (await api.anu.post("/came-up", json={"title": "x", "since": ist(2026, 12, 9, 14).isoformat(),
                                                   "client_key": "cu-1"})).json()
    assert again["task"]["code"] == cu["code"]
    assert len(await sql("SELECT id FROM task WHERE came_up AND idempotency_key='cu-1'")) == 1


async def test_came_up_is_all_or_nothing(api, sql, world):
    clock.freeze(ist(2026, 12, 9, 15))
    mine = await _new(api, title="Mine", plan_date="2026-12-09")
    not_mine = await _new(api, "bina", title="Not Anu's")
    before = len(await sql("SELECT id FROM task"))
    r = await api.anu.post("/came-up", json={"title": "Should not exist", "since": ist(2026, 12, 9, 14).isoformat(),
                                              "move_codes": [mine["code"], not_mine["code"]]})
    assert r.status_code == 404
    assert len(await sql("SELECT id FROM task")) == before
    assert (await api.anu.get(f"/tasks/{mine['code']}")).json()["task"]["plan_date"] == "2026-12-09"


async def test_worked_today_counts_overlap_once(api):
    clock.freeze(ist(2026, 12, 9, 9))
    t1 = await _new(api, "arun", title="Parallel 1")
    t2 = await _new(api, "arun", title="Parallel 2")
    await api.arun.post(f"/tasks/{t1['code']}/start")
    await api.arun.post(f"/tasks/{t2['code']}/start")
    clock.freeze(ist(2026, 12, 9, 10))
    day = (await api.arun.get("/me/day")).json()
    assert day["totals"]["worked_minutes"] == 60
    assert {s["task_code"] for s in day["running"]} == {t1["code"], t2["code"]}
    team = (await api.director.get("/team/today")).json()
    arun = next(p for p in team["people"] if p["name"] == "Arun")
    assert arun["worked_minutes"] == 60 and len(arun["running"]) == 2
    await api.arun.post(f"/tasks/{t1['code']}/complete")
    await api.arun.post(f"/tasks/{t2['code']}/complete")


async def test_forgotten_timer_is_shown_and_fixed(api):
    clock.freeze(ist(2026, 12, 9, 17))
    t = await _new(api, "arun", title="Left running")
    await api.arun.post(f"/tasks/{t['code']}/start")
    clock.freeze(ist(2026, 12, 10, 9))
    day = (await api.arun.get("/me/day")).json()
    forgotten = [s for s in day["forgotten_timers"] if s["task_code"] == t["code"]]
    assert len(forgotten) == 1
    still_running = (await api.arun.get(f"/tasks/{t['code']}")).json()["task"]
    assert still_running["running_user_ids"] == [api.arun.id]          # never closed silently
    sid = forgotten[0]["id"]
    fixed = (await api.arun.patch(f"/sessions/{sid}", json={"ended_at": ist(2026, 12, 9, 18).isoformat()})).json()
    assert fixed["state"] == "paused" and fixed["taken_minutes"] == 60


async def test_log_time_afterwards(api):
    clock.freeze(ist(2026, 12, 9, 18))
    t = await _new(api, title="Did it earlier")
    r = await api.anu.post(f"/tasks/{t['code']}/sessions", json={
        "started_at": ist(2026, 12, 9, 9).isoformat(), "ended_at": ist(2026, 12, 9, 12).isoformat()})
    assert r.status_code == 201 and r.json()["taken_minutes"] == 180 and r.json()["state"] == "in_progress"
    bad = await api.anu.post(f"/tasks/{t['code']}/sessions", json={
        "started_at": ist(2026, 12, 9, 12).isoformat(), "ended_at": ist(2026, 12, 9, 9).isoformat()})
    assert bad.status_code == 422
    future = await api.anu.post(f"/tasks/{t['code']}/sessions", json={
        "started_at": ist(2026, 12, 9, 19).isoformat(), "ended_at": ist(2026, 12, 9, 20).isoformat()})
    assert future.status_code == 422
    other = await api.arun.post(f"/tasks/{t['code']}/sessions", json={
        "started_at": ist(2026, 12, 9, 9).isoformat(), "ended_at": ist(2026, 12, 9, 10).isoformat()})
    assert other.status_code == 403


async def test_handover_follows_the_new_department_and_keeps_the_code(api, world):
    t = await _new(api, "director", title="Going across", owner_id=world["users"]["Anu"])
    r = await api.director.post(f"/tasks/{t['code']}/handover", json={"to_user_id": world["users"]["Bina"],
                                                                       "reason": "BD owns this client"})
    moved = r.json()
    assert moved["code"] == t["code"] and moved["owner"]["name"] == "Bina" and moved["dept"]["name"] == "Business Development"
    assert (await api.anu.get(f"/tasks/{t['code']}")).status_code == 404
    no_reason = await api.director.post(f"/tasks/{t['code']}/handover", json={"to_user_id": world["users"]["Anu"],
                                                                               "reason": ""})
    assert no_reason.status_code == 422


async def test_stuck_flag_and_reason(api):
    t = await _new(api, title="Needs access")
    b = (await api.anu.post(f"/tasks/{t['code']}/block", json={"reason": "Waiting for AWS access"})).json()
    assert b["blocked"] and b["blocked_reason"] == "Waiting for AWS access" and b["state"] == "not_started"
    team = (await api.director.get("/team/today")).json()
    assert any(x["code"] == t["code"] for p in team["people"] for x in p["blocked"])
    u = (await api.anu.post(f"/tasks/{t['code']}/unblock")).json()
    assert not u["blocked"]


async def test_panel_has_everything(api):
    t = await _new(api, title="Panel task")
    await api.anu.post(f"/tasks/{t['code']}/checklist", json={"title": "Step one"})
    await api.anu.post(f"/tasks/{t['code']}/comments", json={"text": "Started on this"})
    d = (await api.anu.get(f"/tasks/{t['code']}")).json()
    assert d["checklist"][0]["title"] == "Step one" and d["comments"][0]["text"] == "Started on this"
    item = d["checklist"][0]["id"]
    await api.anu.patch(f"/tasks/{t['code']}/checklist/{item}", json={"done": True})
    d = (await api.anu.get(f"/tasks/{t['code']}")).json()
    assert d["checklist"][0]["done"] is True and d["task"]["can_edit"] is True
    assert [h["type"] for h in d["history"]][:3] == ["checklist.updated", "comment.added", "checklist.added"]
    assert (await api.arun.get(f"/tasks/{t['code']}")).json()["task"]["can_edit"] is False


async def test_my_day_columns(api):
    clock.freeze(ist(2026, 12, 9, 10))
    await _new(api, "hari", title="today col", plan_date="2026-12-09")
    await _new(api, "hari", title="overdue col", plan_date="2026-12-01")
    await _new(api, "hari", title="tomorrow col", plan_date="2026-12-10")
    await _new(api, "hari", title="upcoming col", plan_date="2026-12-20")
    await _new(api, "hari", title="someday col")
    cols = (await api.hari.get("/me/day")).json()["columns"]
    titles = {k: {t["title"] for t in v} for k, v in cols.items()}
    assert {"today col", "overdue col"} <= titles["today"] and "tomorrow col" in titles["tomorrow"]
    assert "upcoming col" in titles["upcoming"] and "someday col" in titles["someday"]


async def test_sheet_pages_and_filters(api):
    for i in range(5):
        await _new(api, "bala", title=f"sheet row {i}")
    first = (await api.bala.get("/sheet?q=sheet row&limit=2")).json()
    assert len(first["rows"]) == 2 and first["next_cursor"]
    second = (await api.bala.get(f"/sheet?q=sheet row&limit=2&cursor={first['next_cursor']}")).json()
    assert not {r["code"] for r in first["rows"]} & {r["code"] for r in second["rows"]}


async def test_calendar_week(api):
    clock.freeze(ist(2026, 12, 9, 18))
    t = await _new(api, "hari", title="calendar task", plan_date="2026-12-11")
    await api.hari.post(f"/tasks/{t['code']}/sessions", json={
        "started_at": ist(2026, 12, 9, 9).isoformat(), "ended_at": ist(2026, 12, 9, 11).isoformat()})
    cal = (await api.hari.get("/calendar?view=week&date=2026-12-09")).json()
    assert cal["from"] == "2026-12-07" and cal["to"] == "2026-12-13"
    assert cal["worked_minutes"][str(api.hari.id)]["2026-12-09"] >= 120
    assert any(p["code"] == t["code"] for p in cal["planned"])


async def test_delete_hides_it_everywhere(api):
    t = await _new(api, title="Delete me")
    r = await api.anu.delete(f"/tasks/{t['code']}")
    assert r.status_code == 200 and r.json()["deleted"]
    assert (await api.anu.get(f"/tasks/{t['code']}")).status_code == 404
    assert (await api.arun.delete(f"/tasks/{t['code']}")).status_code == 404


async def test_twenty_people_at_once(api, sql):
    """Simultaneous creates never share a code; simultaneous ▶ presses open exactly one timer."""
    import asyncio
    made = await asyncio.gather(*[api.anu.post("/tasks", json={"title": f"rush {i}"}) for i in range(20)])
    codes = [r.json()["code"] for r in made]
    assert all(r.status_code == 201 for r in made) and len(set(codes)) == 20
    t = made[0].json()
    starts = await asyncio.gather(*[api.anu.post(f"/tasks/{t['code']}/start") for _ in range(10)])
    assert all(r.status_code == 200 for r in starts)
    open_ = await sql("SELECT id FROM cos_work_session WHERE task_id=:i AND ended_at IS NULL AND NOT is_deleted", i=t["id"])
    assert len(open_) == 1
    edits = await asyncio.gather(*[api.anu.patch(f"/tasks/{t['code']}", json={"version": t["version"] + 1, "title": f"v{i}"})
                                   for i in range(5)])
    assert sorted(r.status_code for r in edits) == [200, 409, 409, 409, 409]
