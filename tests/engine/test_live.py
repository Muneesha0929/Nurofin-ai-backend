"""Live updates: a change reaches every allowed screen, never a screen that isn't allowed,
and a screen that was offline catches up on exactly what it missed."""
import asyncio
from datetime import timedelta

from app.db.session import SessionLocal
from app.engine import bus as bus_mod
from app.engine import clock, policy


async def _actor(world, name):
    async with SessionLocal() as db:
        return await policy.load_actor(db, world["users"][name])


async def _next(sub, match, timeout=3.0):
    """Wait for the first message on this screen that matches."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        left = end - loop.time()
        if left <= 0:
            return None
        try:
            m = await asyncio.wait_for(sub.queue.get(), left)
        except asyncio.TimeoutError:
            return None
        if match(m):
            return m


async def test_a_start_reaches_allowed_screens_only(live, api, world):
    t = (await api.anu.post("/tasks", json={"title": "Live one"})).json()
    screens = {n: live.subscribe(await _actor(world, n)) for n in ("Director", "Hari", "Arun", "Bina", "Olga")}
    try:
        await api.anu.post(f"/tasks/{t['code']}/start")
        is_it = lambda m: m.get("type") == "task.started" and m.get("task", {}).get("code") == t["code"]  # noqa: E731
        for name in ("Director", "Hari", "Arun"):
            m = await _next(screens[name], is_it)
            assert m and m["task"]["running_user_ids"] == [world["users"]["Anu"]], name
        for name in ("Bina", "Olga"):
            assert await _next(screens[name], is_it, timeout=0.7) is None, name
    finally:
        for s in screens.values():
            live.unsubscribe(s)
        await api.anu.post(f"/tasks/{t['code']}/pause")


async def test_old_page_changes_are_live_too(live, api, sql, world):
    t = (await api.anu.post("/tasks", json={"title": "Edited on the old page"})).json()
    sir = live.subscribe(await _actor(world, "Director"))
    try:
        await sql("UPDATE task SET title = 'Renamed on the old page' WHERE id = :i", i=t["id"])
        m = await _next(sir, lambda m: m.get("task", {}).get("code") == t["code"] and m["source"] == "v1")
        assert m and m["task"]["title"] == "Renamed on the old page"
    finally:
        live.unsubscribe(sir)


async def test_handover_tells_the_old_department_to_drop_it(live, api, world):
    t = (await api.director.post("/tasks", json={"title": "Moving away", "owner_id": world["users"]["Anu"]})).json()
    arun = live.subscribe(await _actor(world, "Arun"))
    try:
        await api.director.post(f"/tasks/{t['code']}/handover", json={"to_user_id": world["users"]["Bina"],
                                                                        "reason": "BD takes it"})
        m = await _next(arun, lambda m: m.get("type") == "task.handed_over")
        assert m and m["task"] == {"id": t["id"], "code": t["code"], "out_of_view": True} and m["data"] == {}
    finally:
        live.unsubscribe(arun)


async def test_offline_screen_catches_up(live, api, world, sql):
    last = (await sql("SELECT max(id) AS m FROM cos_event"))[0]["m"]
    t = (await api.anu.post("/tasks", json={"title": "Done while you were away"})).json()
    await api.anu.post(f"/tasks/{t['code']}/complete")
    async with SessionLocal() as db:
        missed, resync = await bus_mod.replay(db, await _actor(world, "Hari"), last)
        assert not resync
        mine = [m for m in missed if m.get("task", {}).get("code") == t["code"]]
        assert [m["type"] for m in mine] == ["task.created", "task.completed"]
        assert mine[-1]["task"]["state"] == "completed"
        hidden, _ = await bus_mod.replay(db, await _actor(world, "Bina"), last)
        assert not [m for m in hidden if m.get("task", {}).get("code") == t["code"]]
    # away longer than the replay window (24 h): the screen is told to reload instead
    clock.freeze(clock.now() + timedelta(days=2))
    async with SessionLocal() as db:
        missed, resync = await bus_mod.replay(db, await _actor(world, "Hari"), last)
        assert resync is True and missed == []


async def test_slow_screen_is_told_to_resync_not_silently_dropped(world):
    sub = bus_mod.Subscriber(await _actor(world, "Hari"))
    for i in range(bus_mod.QUEUE_SIZE + 5):
        sub.offer({"id": i, "type": "task.updated"})
    assert sub.overflowed and sub.queue.qsize() == 1
    assert sub.queue.get_nowait()["type"] == "resync"


async def test_stream_ticket_is_one_use(api):
    from app.api.v2 import stream
    from app.engine.errors import Forbidden
    ticket = (await api.anu.post("/stream/ticket")).json()["ticket"]
    assert stream._redeem(ticket) == api.anu.id
    try:
        stream._redeem(ticket)
        raise AssertionError("a ticket worked twice")
    except Forbidden:
        pass
