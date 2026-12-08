"""A script that ran out of time and ended later: its answer reaches the agent.

    pytest tests/test_late.py
"""
import asyncio
import json

import bridge
from test_bridge import FakePlugin, make_client, run, until


async def hello(plugin, name="Draft", sig="doc-a"):
    await plugin.ws.send_str(json.dumps({"type": "hello", "name": name, "docSig": sig}))
    await asyncio.sleep(0.05)


async def file_of(c):
    body = await (await c.get("/status")).json()
    return body["files"][0]


async def time_out(c, plugin, agent="writer"):
    r = await c.post("/exec", json={"code": "big", "timeout": 0.2, "agent": agent})
    assert r.status == 504
    return await r.json(), plugin.exec_ids[-1]


def answer(plugin, rid, **message):
    return plugin.ws.send_str(json.dumps(dict({"type": "result", "id": rid}, **message)))


CHANGES = {"created": 40, "changed": 3, "deleted": 0,
           "items": [{"op": "+", "id": "1:2", "name": "Card", "type": "FRAME"}]}


def test_the_504_says_where_the_account_will_come_from():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            body, _ = await time_out(c, plugin)
            assert "`figaro wait`" in body["warning"]
        await c.close()
    run(go())


def test_status_keeps_the_late_answer_of_a_finished_script():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin)
            assert "ended" not in await file_of(c)  # still running: nothing to tell yet
            await answer(plugin, rid, value=1, changes=CHANGES)
            assert await until(lambda: bridge.ABANDONED == {})
            ended = (await file_of(c))["ended"]
            assert ended["ok"] is True and ended["agent"] == "writer" and ended["rid"] == rid[:8]
            assert ended["changes"]["created"] == 40 and ended["changes"]["items"][0]["name"] == "Card"
            assert isinstance(ended["ran_s"], int) and "told" not in ended
        await c.close()
    run(go())


def test_a_late_error_keeps_its_text_and_the_answer_is_trimmed():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin)
            many = dict(CHANGES, items=[{"op": "+", "id": f"1:{i}"} for i in range(500)])
            await plugin.ws.send_str(json.dumps(
                {"type": "error", "id": rid, "text": "in an unloaded font " + "x" * 5000,
                 "changes": many}))
            assert await until(lambda: bridge.ENDED)
            ended = (await file_of(c))["ended"]
            assert ended["ok"] is False and ended["error"].startswith("in an unloaded font")
            assert len(ended["error"]) < 1100 and "h.setText" in ended["hint"]
            assert len(ended["changes"]["items"]) == bridge.ENDED_ITEMS
            assert ended["changes"]["itemsMore"] == 500 - bridge.ENDED_ITEMS
        await c.close()
    run(go())


def test_the_agents_next_call_gets_one_notice_line_once():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin, agent="writer")
            await answer(plugin, rid, value=1, changes=CHANGES)
            assert await until(lambda: bridge.ABANDONED == {})
            plugin.reply = lambda code: {"text": "ok", "value": 1}
            # the CLI's own quick reads print no notice, so they don't take it; nor does a probe
            for extra in ({"quick": True}, {"probe": True}):
                r = await c.post("/exec", json={"code": "x", "timeout": 2, "agent": "writer", **extra})
                assert "ran out of time" not in ((await r.json()).get("notice") or "")
            assert "ended" in await file_of(c)
            r = await c.post("/exec", json={"code": "x", "timeout": 2, "agent": "writer"})
            notice = (await r.json())["notice"]
            assert "ran out of time, has ended: finished after" in notice and "+40 ~3" in notice
            assert "\n" not in notice
            r = await c.post("/exec", json={"code": "x", "timeout": 2, "agent": "writer"})
            assert "ran out of time" not in ((await r.json()).get("notice") or "")
            # a script finished after it: old news, `figaro wait` has nothing to say any more
            assert "ended" not in await file_of(c)
        await c.close()
    run(go())


def test_another_agents_script_finishing_makes_it_old_news():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin, agent="writer")
            await answer(plugin, rid, value=1)
            assert await until(lambda: bridge.ABANDONED == {})
            plugin.reply = lambda code: {"text": "ok", "value": 1}
            r = await c.post("/exec", json={"code": "x", "timeout": 2, "agent": "other"})
            assert "ran out of time" not in ((await r.json()).get("notice") or "")
            assert "ended" not in await file_of(c)
        await c.close()
    run(go())


def test_the_notice_is_one_line_and_short_for_a_long_multi_line_error():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin)
            await plugin.ws.send_str(json.dumps(
                {"type": "error", "id": rid, "text": "first\nsecond\n  third " + "y" * 500}))
            assert await until(lambda: bridge.ENDED)
            plugin.reply = lambda code: {"text": "ok", "value": 1}
            r = await c.post("/exec", json={"code": "x", "timeout": 2, "agent": "writer"})
            notice = (await r.json())["notice"]
            assert "\n" not in notice and "failed after" in notice and "first second third" in notice
            assert len(notice.split("; ")[0]) < 400
        await c.close()
    run(go())


def test_a_probe_that_ran_out_of_time_is_no_agents_script():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin, agent="writer")
            await answer(plugin, rid, value=1)
            assert await until(lambda: bridge.ABANDONED == {})
            r = await c.post("/exec", json={"code": "probe", "timeout": 0.2, "probe": True})
            assert r.status == 504
            probe = plugin.exec_ids[-1]
            await answer(plugin, probe, type="error", text="library requests hang")
            assert await until(lambda: bridge.ABANDONED == {})
            ended = (await file_of(c))["ended"]  # the real agent's record is still there
            assert ended["agent"] == "writer" and ended["ok"] is True
        await c.close()
    run(go())


def test_wait_acknowledging_the_account_keeps_the_next_reply_quiet():
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin, agent="my agent")
            await answer(plugin, rid, value=1)
            assert await until(lambda: bridge.ABANDONED == {})
            # another name acknowledging changes nothing
            await c.get("/status", params={"ack": rid[:8], "agent": "other"})
            assert bridge.ENDED and not next(iter(bridge.ENDED.values()))["told"]
            await c.get("/status", params={"ack": rid[:8], "agent": "my agent"})
            plugin.reply = lambda code: {"text": "ok", "value": 1}
            r = await c.post("/exec", json={"code": "x", "timeout": 2, "agent": "my agent"})
            assert "ran out of time" not in ((await r.json()).get("notice") or "")
        await c.close()
    run(go())


def test_old_accounts_expire_with_their_files(monkeypatch):
    async def go():
        c = await make_client()
        async with FakePlugin(c, reply=lambda code: {"type": "__drop__"}) as plugin:
            await hello(plugin)
            _, rid = await time_out(c, plugin)
            await answer(plugin, rid, value=1)
            assert await until(lambda: bridge.ENDED)
        # the window is gone: no file lists the record any more, only the sweep can drop it
        assert await until(lambda: not bridge.PLUGINS)
        assert (await (await c.get("/status")).json())["files"] == []
        assert bridge.ENDED, "kept while it is young"
        monkeypatch.setattr(bridge, "ENDED_KEEP", -1)
        await c.get("/status")
        assert bridge.ENDED == {}
        await c.close()
    run(go())


def test_pct_round_trips_through_a_query():
    from urllib.parse import parse_qs

    import figaro
    for name in ("a b", "x&y=z#%", "caf\u00e9 \U0001F3A8", "a+b", ""):
        query = "ack=ab12cd34&agent=" + figaro._pct(name)
        assert parse_qs(query, keep_blank_values=True)["agent"] == [name]
