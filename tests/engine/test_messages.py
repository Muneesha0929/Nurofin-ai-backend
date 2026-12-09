"""Sir writes, the team receives it live, marks it seen, and sir sees who has seen it."""
import asyncio

from app.db.session import SessionLocal
from app.engine import policy
from tests.engine.test_live import _next


async def test_director_message_to_a_department(api, world, live):
    async with SessionLocal() as db:
        anu = live.subscribe(await policy.load_actor(db, world["users"]["Anu"]))
        bina = live.subscribe(await policy.load_actor(db, world["users"]["Bina"]))
    try:
        r = await api.director.post("/messages", json={"body": "Product: demo moves to Thursday 4pm",
                                                       "dept_ids": [world["depts"]["PROD"]], "important": True})
        assert r.status_code == 201, r.text
        mid = r.json()["id"]
        m = await _next(anu, lambda m: m.get("type") == "message.posted" and m.get("message_id") == mid)
        assert m and m["message"]["body"].startswith("Product: demo") and m["message"]["seen"] is False
        assert m["message"]["seen_by"] is None             # only the author sees who has read it
        assert await _next(bina, lambda m: m.get("message_id") == mid, timeout=0.7) is None
    finally:
        live.unsubscribe(anu)
        live.unsubscribe(bina)

    assert all(x["id"] != mid for x in (await api.bina.get("/messages")).json()["messages"])
    day = (await api.anu.get("/me/day")).json()
    assert any(x["id"] == mid for x in day["messages"]["unread"])
    await api.anu.post(f"/messages/{mid}/read")
    await api.anu.post(f"/messages/{mid}/read")            # twice is harmless
    mine = next(x for x in (await api.director.get("/messages")).json()["messages"] if x["id"] == mid)
    assert [s["name"] for s in mine["seen_by"]] == ["Anu"]
    day = (await api.anu.get("/me/day")).json()
    assert not any(x["id"] == mid for x in day["messages"]["unread"])


async def test_who_may_message_whom(api, world):
    u, d = world["users"], world["depts"]
    assert (await api.anu.post("/messages", json={"body": "hi all", "to_all": True})).status_code == 403
    assert (await api.anu.post("/messages", json={"body": "hi team", "dept_ids": [d["PROD"]]})).status_code == 201
    assert (await api.anu.post("/messages", json={"body": "hi BD", "dept_ids": [d["BD"]]})).status_code == 403
    assert (await api.anu.post("/messages", json={"body": "hi sir", "user_ids": [u["Director"]]})).status_code == 201
    assert (await api.anu.post("/messages", json={"body": "hi Bina", "user_ids": [u["Bina"]]})).status_code == 403
    assert (await api.hari.post("/messages", json={"body": "hi Arun", "user_ids": [u["Arun"]]})).status_code == 201
    assert (await api.director.post("/messages", json={"body": "hi everyone", "to_all": True})).status_code == 201
    assert (await api.olga.post("/messages", json={"body": "nobody", "user_ids": []})).status_code == 422


async def test_reply_reaches_the_author(api, world):
    r = (await api.director.post("/messages", json={"body": "Anu, status on the release?",
                                                    "user_ids": [world["users"]["Anu"]]})).json()
    reply = await api.anu.post("/messages", json={"body": "Shipping at 5", "parent_id": r["id"]})
    assert reply.status_code == 201
    inbox = (await api.director.get("/messages")).json()["messages"]
    assert any(m["body"] == "Shipping at 5" and m["parent_id"] == r["id"] for m in inbox)
    assert not any(m["body"] == "Shipping at 5" for m in (await api.arun.get("/messages")).json()["messages"])


async def test_withdraw(api, world):
    r = (await api.director.post("/messages", json={"body": "oops", "to_all": True})).json()
    assert (await api.anu.delete(f"/messages/{r['id']}")).status_code == 403
    assert (await api.director.delete(f"/messages/{r['id']}")).status_code == 200
    assert not any(m["id"] == r["id"] for m in (await api.anu.get("/messages")).json()["messages"])
    await asyncio.sleep(0)
