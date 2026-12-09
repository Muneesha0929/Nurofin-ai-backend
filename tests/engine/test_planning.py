"""Path codes (PROD-1.2.3), the day timeline (slots and blocks) and Sir's priority on objectives."""
import pytest

from app.engine import clock
from tests.engine.conftest import ist


@pytest.fixture
async def objective(sql, world):
    """PROD-1 'Payout dashboard' with sub-objective PROD-1.1, in the quarter that holds 9 Dec 2026."""
    async def make(title, parent=None, seq=1):
        return (await sql("""
            INSERT INTO cos_objective (department_id, fiscal_year, quarter_number, parent_id, title, seq,
                                       next_child_seq, status, progress, progress_manual, sort_order,
                                       created_at, updated_at, is_deleted)
            VALUES (:d, 2026, 3, :p, :t, :s, 1, 'not_started', 0, false, 0, now(), now(), false) RETURNING id
        """, d=world["depts"]["PROD"], p=parent, t=title, s=seq))[0]["id"]
    clock.freeze(ist(2026, 12, 9, 9))
    top = await make("Payout dashboard")
    await sql("UPDATE cos_objective SET next_child_seq = 2 WHERE id = :i", i=top)
    sub = await make("Bank status", parent=top)
    return {"top": top, "sub": sub}


# --------------------------------------------------------------------------- codes

async def test_task_under_objective_gets_path_code_and_keeps_its_key(api, objective):
    t = (await api.anu.post("/tasks", json={"title": "Webhook", "objective_id": objective["sub"]})).json()
    assert t["path_code"] == "PROD-1.1.1" and t["code"] == f"T{t['id']}"
    assert t["objective"]["code"] == "PROD-1.1"
    # people can type the path code
    r = await api.anu.get("/tasks/prod-1.1.1")
    assert r.status_code == 200 and r.json()["task"]["code"] == t["code"]

    s1 = (await api.anu.post("/tasks", json={"title": "Retry", "parent_code": t["code"]})).json()
    s2 = (await api.anu.post("/tasks", json={"title": "Logs", "parent_code": t["code"]})).json()
    assert (s1["path_code"], s2["path_code"]) == ("PROD-1.1.1.1", "PROD-1.1.1.2")
    # removing a subtask no longer renumbers the next one (main did)
    await api.anu.delete(f"/tasks/{s1['code']}")
    s3 = (await api.anu.post("/tasks", json={"title": "Alerts", "parent_code": t["code"]})).json()
    assert (await api.anu.get(f"/tasks/{s2['code']}")).json()["task"]["path_code"] == "PROD-1.1.1.2"
    assert s3["path_code"] == "PROD-1.1.1.3"


async def test_moving_a_task_to_another_objective_moves_its_code(api, objective):
    t = (await api.anu.post("/tasks", json={"title": "Move me", "objective_id": objective["top"]})).json()
    kid = (await api.anu.post("/tasks", json={"title": "Kid", "parent_code": t["code"]})).json()
    assert t["path_code"] == "PROD-1.2" and kid["path_code"] == "PROD-1.2.1"
    r = await api.anu.post(f"/tasks/{t['code']}/objective", json={"objective_id": objective["sub"]})
    assert r.status_code == 200 and r.json()["path_code"] == "PROD-1.1.1"
    assert (await api.anu.get(f"/tasks/{kid['code']}")).json()["task"]["path_code"] == "PROD-1.1.1.1"
    r = await api.anu.post(f"/tasks/{t['code']}/objective", json={"objective_id": None})
    assert r.json()["path_code"] is None and r.json()["objective"] is None


async def test_old_page_link_gives_a_code(api, sql, objective):
    t = (await api.anu.post("/tasks", json={"title": "Linked on main"})).json()
    await sql("INSERT INTO cos_objective_task (objective_id, task_id, seq, created_at, updated_at, is_deleted) "
              "VALUES (:o, :t, 7, now(), now(), false)", o=objective["top"], t=t["id"])
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["path_code"] == "PROD-1.7"


async def test_quick_add_into_another_department_goes_to_its_head(api, world):
    r = await api.director.post("/tasks", json={"title": "Pitch deck", "dept_id": world["depts"]["BD"]})
    assert r.status_code == 201 and r.json()["owner"]["name"] == "Bala"


# --------------------------------------------------------------------------- day timeline

async def test_drop_on_timeline_and_stack_into_one_block(api, sql):
    clock.freeze(ist(2026, 12, 9, 9))
    a = (await api.anu.post("/tasks", json={"title": "Rotate keys", "estimate_minutes": 30})).json()
    b = (await api.anu.post("/tasks", json={"title": "Firewall rules"})).json()
    r = await api.anu.post("/plan", json={"codes": [a["code"]], "date": "2026-12-09", "start": "11:00"})
    assert r.status_code == 200 and r.json()["tasks"][0]["slot"] == {"start": "11:00", "end": "11:30"}
    # stretch the block, then drop another task onto it: same slot = same block
    r = await api.anu.post("/plan", json={"codes": [a["code"], b["code"]], "date": "2026-12-09", "start": "11:00", "end": "12:00"})
    assert [t["slot"] for t in r.json()["tasks"]] == [{"start": "11:00", "end": "12:00"}] * 2
    # the old app sees the same slot
    row = (await sql("SELECT scheduled_start_time, scheduled_end_time FROM task WHERE id = :i", i=b["id"]))[0]
    assert (row["scheduled_start_time"], row["scheduled_end_time"]) == ("11:00", "12:00")
    # and a slot set on the old app shows here
    await sql("UPDATE task SET scheduled_start_time = '14:30', scheduled_end_time = '15:00' WHERE id = :i", i=b["id"])
    assert (await api.anu.get(f"/tasks/{b['code']}")).json()["task"]["slot"] == {"start": "14:30", "end": "15:00"}
    # off the clock: keeps the day
    r = await api.anu.post("/plan", json={"codes": [a["code"]], "date": "2026-12-09"})
    assert r.json()["tasks"][0]["slot"] is None and r.json()["tasks"][0]["plan_date"] == "2026-12-09"


async def test_plan_rules(api):
    clock.freeze(ist(2026, 12, 9, 9))
    a = (await api.anu.post("/tasks", json={"title": "Today thing", "plan_date": "2026-12-09"})).json()
    r = await api.anu.post("/plan", json={"codes": [a["code"]], "date": "2026-12-09", "start": "12:00", "end": "11:00"})
    assert r.status_code == 422
    r = await api.anu.post("/plan", json={"codes": [a["code"]], "date": "2026-12-10", "start": "10:00"})
    assert r.status_code == 422   # pushing today's work to tomorrow needs a reason
    r = await api.anu.post("/plan", json={"codes": [a["code"]], "date": "2026-12-10", "start": "10:00", "reason": "Waiting on bank"})
    assert r.status_code == 200 and r.json()["tasks"][0]["moved"]["reason"] == "Waiting on bank"
    r = await api.bina.post("/plan", json={"codes": [a["code"]], "date": "2026-12-09", "start": "10:00"})
    assert r.status_code in (403, 404)


# --------------------------------------------------------------------------- Sir's priority on objectives

async def test_objective_priority_flows_to_tasks_and_subtasks(api, objective):
    t = (await api.anu.post("/tasks", json={"title": "Under it", "objective_id": objective["sub"]})).json()
    kid = (await api.anu.post("/tasks", json={"title": "Under that", "parent_code": t["code"]})).json()
    own = (await api.anu.post("/tasks", json={"title": "Own mark", "objective_id": objective["top"]})).json()
    await api.director.post(f"/tasks/{own['code']}/priority", json={"priority": "P3"})

    assert (await api.anu.post(f"/objectives/{objective['top']}/priority", json={"priority": "P1"})).status_code == 403
    r = await api.director.post(f"/objectives/{objective['top']}/priority", json={"priority": "P1"})
    assert r.status_code == 200
    for code in (t["code"], kid["code"]):
        x = (await api.anu.get(f"/tasks/{code}")).json()["task"]
        assert x["priority"] == "P1" and x["priority_info"]["by_sir"] and x["priority_info"]["from_objective"] == "PROD-1"
    # a mark made on the task itself wins
    assert (await api.anu.get(f"/tasks/{own['code']}")).json()["task"]["priority"] == "P3"

    # a sub-objective's own mark beats its parent's
    await api.director.post(f"/objectives/{objective['sub']}/priority", json={"priority": "P2"})
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["priority"] == "P2"

    # a new subtask picks it up too; the lanes show the objective once, the owner sees their task
    late = (await api.anu.post("/tasks", json={"title": "Added later", "parent_code": t["code"]})).json()
    assert late["priority"] == "P2"
    team = (await api.director.get("/priorities")).json()
    assert [o["code"] for o in team["objectives"]["P1"]] == ["PROD-1"]
    assert [o["code"] for o in team["objectives"]["P2"]] == ["PROD-1.1"]
    assert t["code"] not in [x["code"] for x in team["P2"]]
    mine = (await api.anu.get("/priorities?mine=true")).json()
    assert t["code"] in [x["code"] for x in mine["P2"]]

    # clearing takes back only what the objective put there
    await api.director.post(f"/objectives/{objective['sub']}/priority", json={"priority": None})
    await api.director.post(f"/objectives/{objective['top']}/priority", json={"priority": None})
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["priority"] is None
    assert (await api.anu.get(f"/tasks/{own['code']}")).json()["task"]["priority"] == "P3"


async def test_old_page_objective_priority_reaches_tasks(api, sql, objective):
    t = (await api.anu.post("/tasks", json={"title": "Old page mark", "objective_id": objective["top"]})).json()
    await sql("UPDATE cos_objective SET priority = 'P1' WHERE id = :i", i=objective["top"])
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["priority"] == "P1"


async def test_tree_lists_departments_and_objectives(api, objective):
    tree = (await api.anu.get("/tree")).json()
    assert {d["code"] for d in tree["departments"]} >= {"PROD"}
    mine = [o for o in tree["objectives"] if o["id"] in objective.values()]
    assert [o["code"] for o in mine] == ["PROD-1", "PROD-1.1"] and mine[1]["parent_id"] == objective["top"]
