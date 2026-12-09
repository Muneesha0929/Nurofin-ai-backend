"""Who can see and do what: the role x action table, one row per case, through the real API."""
import pytest

ANU_TASK = {}


async def _anu_task(api):
    if "code" not in ANU_TASK:
        r = await api.anu.post("/tasks", json={"title": "Anu's policy task"})
        assert r.status_code == 201, r.text
        ANU_TASK["code"] = r.json()["code"]
    return ANU_TASK["code"]


# who, can see Anu's task (Product dept)
SEE = [("director", True), ("hari", True), ("anu", True), ("arun", True), ("bala", False), ("bina", False),
       ("olga", False)]


@pytest.mark.parametrize("who,allowed", SEE)
async def test_see_a_task(api, who, allowed):
    code = await _anu_task(api)
    r = await getattr(api, who).get(f"/tasks/{code}")
    assert r.status_code == (200 if allowed else 404), (who, r.text)


# who can change it (start the timer): owner, her HOD, the Director. A teammate can see but not change.
EDIT = [("director", 200), ("hari", 200), ("anu", 200), ("arun", 403), ("bala", 404), ("olga", 404)]


@pytest.mark.parametrize("who,status", EDIT)
async def test_change_a_task(api, who, status):
    code = await _anu_task(api)
    r = await getattr(api, who).post(f"/tasks/{code}/start")
    assert r.status_code == status, (who, r.text)
    if status == 200:
        await getattr(api, who).post(f"/tasks/{code}/pause")


# who can give a task to whom
ASSIGN = [("anu", "Arun", 403), ("anu", "Anu", 201), ("hari", "Anu", 201), ("hari", "Bina", 403),
          ("bala", "Bina", 201), ("director", "Bina", 201), ("director", "Olga", 201), ("olga", "Anu", 403)]


@pytest.mark.parametrize("who,to,status", ASSIGN)
async def test_assign(api, world, who, to, status):
    r = await getattr(api, who).post("/tasks", json={"title": f"for {to}", "owner_id": world["users"][to]})
    assert r.status_code == status, (who, to, r.text)


async def test_team_view_is_limited_to_own_department(api, world):
    assert (await api.hari.get(f"/team/today?dept={world['depts']['BD']}")).status_code == 403
    assert (await api.anu.get(f"/team/today?dept={world['depts']['PROD']}")).status_code == 200
    r = await api.director.get(f"/team/today?dept={world['depts']['BD']}")
    assert r.status_code == 200 and {p["name"] for p in r.json()["people"]} == {"Bala", "Bina"}
    names = {p["name"] for p in (await api.anu.get("/team/today")).json()["people"]}
    assert names == {"Hari", "Anu", "Arun"}


async def test_lists_never_leak(api):
    code = await _anu_task(api)
    for who in ("bala", "bina", "olga"):
        rows = (await getattr(api, who).get("/sheet")).json()["rows"]
        assert code not in {t["code"] for t in rows}, who
        found = (await getattr(api, who).get(f"/search?q={code}")).json()["tasks"]
        assert found == [], who


async def test_no_login_no_access(client):
    r = await client.get("/api/v2/me/day")
    assert r.status_code == 401
