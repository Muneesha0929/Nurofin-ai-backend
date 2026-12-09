"""Sir's priorities, the open team, sign-in, live Runway, the activity feed and the org view."""
import pytest

from app.core.config import settings
from tests.engine.test_live import _actor, _next


@pytest.fixture
def open_team(monkeypatch):
    monkeypatch.setattr(settings, "COS_OPEN_TEAM", True)


# --------------------------------------------------------------------------- priorities

async def test_only_sir_and_hods_set_priorities(api):
    t = (await api.anu.post("/tasks", json={"title": "Prio rules"})).json()
    r = await api.anu.post(f"/tasks/{t['code']}/priority", json={"priority": "P1"})
    assert r.status_code == 403
    r = await api.hari.post(f"/tasks/{t['code']}/priority", json={"priority": "P2"})
    assert r.status_code == 200 and r.json()["priority"] == "P2"
    assert r.json()["priority_info"]["by_sir"] is False
    r = await api.bala.post(f"/tasks/{t['code']}/priority", json={"priority": "P1"})
    assert r.status_code in (403, 404)   # another department's HOD


async def test_sirs_priority_locks_and_flows_down(api, sql):
    parent = (await api.anu.post("/tasks", json={"title": "Big launch"})).json()
    child = (await api.anu.post("/tasks", json={"title": "Write copy", "parent_code": parent["code"]})).json()
    done = (await api.anu.post("/tasks", json={"title": "Old bit", "parent_code": parent["code"]})).json()
    await api.anu.post(f"/tasks/{done['code']}/complete")

    r = await api.director.post(f"/tasks/{parent['code']}/priority", json={"priority": "P1", "note": "Client demo Friday"})
    assert r.status_code == 200
    info = r.json()["priority_info"]
    assert info["by_sir"] and info["note"] == "Client demo Friday" and info["set_by"]["name"] == "Director"

    c = (await api.anu.get(f"/tasks/{child['code']}")).json()["task"]
    assert c["priority"] == "P1" and c["priority_info"]["inherited_from"] == parent["code"]
    assert (await api.anu.get(f"/tasks/{done['code']}")).json()["task"]["priority"] is None   # finished work is left alone

    later = (await api.anu.post("/tasks", json={"title": "Late addition", "parent_code": parent["code"]})).json()
    assert later["priority"] == "P1" and later["priority_info"]["by_sir"]

    # the HOD can't overrule Sir, and the old page sees it as Sir's priority
    assert (await api.hari.post(f"/tasks/{parent['code']}/priority", json={"priority": "P3"})).status_code == 403
    row = (await sql("SELECT ceo_priority, ceo_priority_set_by_id FROM task WHERE id = :i", i=parent["id"]))[0]
    assert row["ceo_priority"] == "P1" and row["ceo_priority_set_by_id"] == api.director.id

    # clearing it takes the inherited copies away too
    await api.director.post(f"/tasks/{parent['code']}/priority", json={"priority": None})
    assert (await api.anu.get(f"/tasks/{child['code']}")).json()["task"]["priority"] is None
    assert (await api.anu.get(f"/tasks/{later['code']}")).json()["task"]["priority"] is None


async def test_owner_acknowledges_and_sir_sees_it(api):
    t = (await api.arun.post("/tasks", json={"title": "Call the bank"})).json()
    await api.director.post(f"/tasks/{t['code']}/priority", json={"priority": "P1"})
    board = (await api.director.get("/priorities")).json()
    mine = [x for x in board["P1"] if x["code"] == t["code"]]
    assert mine and mine[0]["priority_info"]["acknowledged_at"] is None
    before = board["not_acknowledged"]

    assert (await api.anu.post(f"/tasks/{t['code']}/priority/ack")).status_code == 403
    r = await api.arun.post(f"/tasks/{t['code']}/priority/ack")
    assert r.status_code == 200 and r.json()["priority_info"]["acknowledged_at"]
    assert (await api.director.get("/priorities")).json()["not_acknowledged"] == before - 1

    # handing it to someone else means the new owner hasn't seen it yet
    await api.director.post(f"/tasks/{t['code']}/handover", json={"to_user_id": api.anu.id, "reason": "Arun is out"})
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["priority_info"]["acknowledged_at"] is None


async def test_priority_is_not_a_plain_edit(api):
    t = (await api.director.post("/tasks", json={"title": "x", "priority": "P2"})).json()
    assert t["priority"] == "P2" and t["priority_info"]["by_sir"]
    r = await api.director.patch(f"/tasks/{t['code']}", json={"version": t["version"], "priority": "P1"})
    assert r.status_code == 200 and r.json()["priority"] == "P2"   # unknown field ignored by the body model
    r = await api.anu.post("/tasks", json={"title": "y", "priority": "P1"})
    assert r.status_code == 403


async def test_old_page_priority_reaches_the_engine(api, sql):
    t = (await api.anu.post("/tasks", json={"title": "Set on the old page"})).json()
    await sql("UPDATE task SET ceo_priority = 'P2' WHERE id = :i", i=t["id"])
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["priority"] == "P2"
    await sql("UPDATE task SET ceo_priority = NULL WHERE id = :i", i=t["id"])
    assert (await api.anu.get(f"/tasks/{t['code']}")).json()["task"]["priority"] is None


# --------------------------------------------------------------------------- open team + private

async def test_open_team_sees_everything_but_edits_only_its_own(api, open_team):
    t = (await api.anu.post("/tasks", json={"title": "Visible to all"})).json()
    assert (await api.bina.get(f"/tasks/{t['code']}")).status_code == 200
    assert (await api.olga.get(f"/tasks/{t['code']}")).status_code == 200
    assert (await api.bina.post(f"/tasks/{t['code']}/start")).status_code == 403
    team = (await api.olga.get("/team/today")).json()
    assert {p["name"] for p in team["people"]} >= {"Anu", "Bina", "Hari", "Director"}


async def test_private_tasks_stay_private(api, open_team):
    t = (await api.anu.post("/tasks", json={"title": "Appraisal notes", "private": True})).json()
    assert t["private"] is True
    assert (await api.bina.get(f"/tasks/{t['code']}")).status_code == 404
    assert (await api.hari.get(f"/tasks/{t['code']}")).status_code == 404   # even the HOD
    assert (await api.director.get(f"/tasks/{t['code']}")).status_code == 200
    found = (await api.bina.get("/search", params={"q": "Appraisal"})).json()["tasks"]
    assert not [x for x in found if x["code"] == t["code"]]
    assert (await api.bina.post(f"/tasks/{t['code']}/private", json={"private": False})).status_code == 404


async def test_open_team_live_and_going_private(live, api, world, open_team):
    t = (await api.anu.post("/tasks", json={"title": "Live for everyone"})).json()
    olga = live.subscribe(await _actor(world, "Olga"))
    try:
        await api.anu.post(f"/tasks/{t['code']}/start")
        m = await _next(olga, lambda m: m.get("type") == "task.started" and m.get("task", {}).get("code") == t["code"])
        assert m and m["task"]["title"] == "Live for everyone"
        await api.anu.post(f"/tasks/{t['code']}/private", json={"private": True})
        m = await _next(olga, lambda m: m.get("type") == "task.private")
        assert m and m["task"] == {"id": t["id"], "code": t["code"], "out_of_view": True} and m["data"] == {}
    finally:
        live.unsubscribe(olga)
        await api.anu.post(f"/tasks/{t['code']}/pause")


# --------------------------------------------------------------------------- sign-in

async def _login(client, email, password):
    return await client.post("/api/v2/auth/login", json={"email": email, "password": password})


async def test_sign_in_and_sign_out(client, world):
    r = await _login(client, "ANU@test.local ", "x")
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    h = {"Authorization": f"Bearer {token}"}
    me = (await client.get("/api/v2/me", headers=h)).json()
    assert me["name"] == "Anu" and me["can"]["runway"] is False
    assert (await client.post("/api/v2/auth/logout", headers=h, json={})).status_code == 200
    r = await client.get("/api/v2/me", headers=h)
    assert r.status_code == 401 and r.json()["error"]["code"] == "signed_out"


async def test_wrong_passwords_lock_sign_in(client, world):
    for _ in range(5):
        r = await _login(client, "arun@test.local", "wrong")
        assert r.status_code == 401
        assert r.json()["error"]["message"] == "That email and password don't match."
    r = await _login(client, "arun@test.local", "x")      # even the right one, for a while
    assert r.status_code == 429
    r = await _login(client, "nobody@test.local", "x")   # unknown email: same answer as a wrong password
    assert r.status_code == 401 and r.json()["error"]["message"] == "That email and password don't match."


async def test_reset_and_forced_change(client, api, world):
    assert (await api.anu.post(f"/people/{api.olga.id}/reset-password")).status_code == 403
    temp = (await api.director.post(f"/people/{api.olga.id}/reset-password")).json()["temporary_password"]
    assert (await _login(client, "olga@test.local", "x")).status_code == 401   # old password is gone
    r = await _login(client, "olga@test.local", temp)
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.get("/api/v2/me/day", headers=h)
    assert r.status_code == 403 and r.json()["error"]["reason"] == "password_change_required"
    assert (await client.get("/api/v2/me", headers=h)).json()["must_change_password"] is True
    r = await client.post("/api/v2/auth/password", headers=h,
                          json={"current_password": temp, "new_password": "short"})
    assert r.status_code == 422
    other = (await _login(client, "olga@test.local", temp)).json()["access_token"]
    r = await client.post("/api/v2/auth/password", headers=h,
                          json={"current_password": temp, "new_password": "olga-new-pass-1"})
    assert r.status_code == 200
    assert (await client.get("/api/v2/me/day", headers=h)).status_code == 200            # this sign-in carries on
    assert (await client.get("/api/v2/me", headers={"Authorization": f"Bearer {other}"})).status_code == 401


async def test_old_tokens_can_be_switched_off(api, monkeypatch):
    assert (await api.anu.get("/me")).status_code == 200
    monkeypatch.setattr(settings, "COS_ACCEPT_V1_TOKENS", False)
    assert (await api.anu.get("/me")).status_code == 401


# --------------------------------------------------------------------------- runway

async def test_runway_is_the_ceos_and_live(live, api, world, sql):
    assert (await api.hari.get("/runway")).status_code == 403
    r = await api.director.get("/runway")
    assert r.status_code == 200 and "summary" in r.json()
    sir = live.subscribe(await _actor(world, "Director"))
    hari = live.subscribe(await _actor(world, "Hari"))
    try:
        r = await api.director.post("/runway/cells", json={"changes": [{"row": "cap", "month": "2026-12", "amount": 500000}]})
        assert r.status_code == 200, r.text
        m = await _next(sir, lambda m: m.get("type") == "runway.changed")
        assert m and m["source"] == "v2" and m["actor_id"] == api.director.id
        assert await _next(hari, lambda m: m.get("type") == "runway.changed", timeout=0.7) is None
        # the old Runway page writing its tables directly is live too: one event per save
        await sql("INSERT INTO cos_fin_capital (day, amount, note, is_deleted, created_at, updated_at) "
                  "VALUES ('2026-12-02', 1, 'old page', false, now(), now()), ('2026-12-03', 2, 'old page', false, now(), now())")
        m = await _next(sir, lambda m: m.get("type") == "runway.changed" and m["source"] == "v1")
        assert m
        assert await _next(sir, lambda m: m.get("type") == "runway.changed", timeout=0.5) is None
    finally:
        live.unsubscribe(sir)
        live.unsubscribe(hari)


# --------------------------------------------------------------------------- pulse + org

async def test_activity_reads_in_plain_words_and_respects_scope(api):
    t = (await api.anu.post("/tasks", json={"title": "Pulse check"})).json()
    await api.anu.post(f"/tasks/{t['code']}/start")
    items = (await api.director.get("/activity")).json()["items"]
    mine = [i for i in items if i["task"] and i["task"]["code"] == t["code"]]
    assert [i["verb"] for i in mine][:2] == ["started", "added"]
    assert mine[0]["actor"]["name"] == "Anu"
    bina = (await api.bina.get("/activity")).json()["items"]          # closed team: not her department
    assert not [i for i in bina if i["task"] and i["task"]["code"] == t["code"]]
    await api.anu.post(f"/tasks/{t['code']}/pause")


async def test_team_view_has_the_hierarchy_and_live_status(api):
    t = (await api.hari.post("/tasks", json={"title": "Working now", "plan_date": None})).json()
    await api.hari.post(f"/tasks/{t['code']}/start")
    team = (await api.director.get("/team/today")).json()
    org = team["org"]
    assert api.director.id in org["directors"]
    prod = next(d for d in org["departments"] if d["code"] == "PROD")
    assert prod["hod_id"] == api.hari.id and api.anu.id in prod["member_ids"]
    assert api.olga.id in org["no_department"]
    hari = next(p for p in team["people"] if p["id"] == api.hari.id)
    assert hari["status"] == "working" and hari["last_active_at"]
    await api.hari.post(f"/tasks/{t['code']}/pause")
