"""The per-document queue: several agents, several Figma files, no conflicts.

    pytest tests/test_queue.py
"""
import asyncio
import json

import bridge
from test_bridge import FakePlugin, hello, make_client, run, until


class Clock:
    """The bridge's `time`, moved by hand: how long a script waited is then exact."""

    def __init__(self):
        self.now = 1_000_000.0

    def time(self):
        return self.now


class GatedPlugin(FakePlugin):
    """Holds each exec until the test releases it."""

    def __init__(self, client):
        super().__init__(client)
        self.open = []  # (id, code) of the scripts it has and hasn't answered
        self.most_open = 0

    async def _pump(self):
        async for msg in self.ws:
            m = json.loads(msg.data)
            self.received.append(m)
            if m.get("type") == "ping":
                await self.ws.send_str(json.dumps({"type": "pong"}))
            elif m.get("type") == "exec":
                self.seen_codes.append(m["code"])
                self.open.append((m["id"], m["code"]))
                self.most_open = max(self.most_open, len(self.open))

    async def release(self):
        rid, code = self.open.pop(0)
        await self.ws.send_str(json.dumps({"type": "result", "id": rid, "text": code}))


def queue_of(sig):
    """(who runs, who waits) in the file's queue."""
    q = bridge.QUEUE.get("doc:" + sig) or {"running": None, "waiting": []}
    return q["running"] and q["running"]["agent"], [w["agent"] for w in q["waiting"]]


class SlowPlugin(FakePlugin):
    """Answers every exec after `delay` seconds, without blocking its socket."""

    def __init__(self, client, delay):
        super().__init__(client)
        self.delay = delay

    async def _pump(self):
        async for msg in self.ws:
            m = json.loads(msg.data)
            self.received.append(m)
            if m.get("type") == "ping":  # a real window answers, and so stays
                await self.ws.send_str(json.dumps({"type": "pong"}))
            elif m.get("type") == "exec":
                self.seen_codes.append(m["code"])
                asyncio.create_task(self._answer(m["id"], m["code"]))

    async def _answer(self, rid, code):
        await asyncio.sleep(self.delay)
        await self.ws.send_str(json.dumps({"type": "result", "id": rid, "text": code}))


def post(c, **body):
    body.setdefault("timeout", 5)
    return c.post("/exec", json=body)


def test_writers_on_one_file_run_one_after_another(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(bridge, "time", clock)

    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            jobs = [asyncio.create_task(post(c, code=f"w{i}", agent=f"agent{i}")) for i in range(3)]
            assert await until(lambda: p.open and len(queue_of("doc-a")[1]) == 2), queue_of("doc-a")
            for n in (1, 2, 3):
                assert await until(lambda: len(p.seen_codes) == n and p.open)
                clock.now += 0.3  # the script runs
                await p.release()
            rs = await asyncio.gather(*jobs)
            assert [r.status for r in rs] == [200, 200, 200]
            assert p.most_open == 1, "writes overlapped instead of queueing"
            waited = sorted([(await r.json())["queued_ms"] for r in rs])
            assert [round(w, -1) for w in waited] == [0, 300, 600]
        await c.close()
    run(go())


def test_different_files_do_not_wait_for_each_other():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as a, GatedPlugin(c) as b:
            await hello(a, "A", "doc-a")
            await hello(b, "B", "doc-b")
            jobs = [asyncio.create_task(post(c, code=code, target=name))
                    for code, name in (("x", "A"), ("y", "B"))]
            assert await until(lambda: a.open and b.open), "one file waited for the other"
            await a.release()
            await b.release()
            rs = await asyncio.gather(*jobs)
            assert [r.status for r in rs] == [200, 200]
            assert a.seen_codes == ["x"] and b.seen_codes == ["y"]
        await c.close()
    run(go())


def test_busy_file_gives_up_without_running():
    """A caller that won't wait longer than queue_timeout gets 503 'file busy',
    and its script is never sent — so retrying it is safe."""
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            first = asyncio.create_task(post(c, code="long", agent="designer"))
            assert await until(lambda: p.open)  # the designer has the file
            r = await post(c, code="impatient", agent="copywriter", queue_timeout=0.2)
            body = await r.json()
            assert r.status == 503 and "file busy" in body["error"]
            assert body["busy"]["running"] == "designer"
            await p.release()
            assert (await first).status == 200
            assert p.seen_codes == ["long"], "the impatient script must not run"
        await c.close()
    run(go())


def test_two_tabs_on_one_document_share_one_queue():
    """Same document in two tabs = two connections, one document: writes routed
    to either tab must still queue behind each other."""
    async def go():
        c = await make_client()
        async with SlowPlugin(c, 0.3) as tab1, SlowPlugin(c, 0.3) as tab2:
            await hello(tab1, "A", "doc-a")
            await hello(tab2, "A", "doc-a")
            conns = [f["conn"] for f in (await (await c.get("/targets")).json())["files"]]
            t0 = asyncio.get_running_loop().time()
            rs = await asyncio.gather(post(c, code="1", target=conns[0]),
                                      post(c, code="2", target=conns[1]))
            assert [r.status for r in rs] == [200, 200]
            assert asyncio.get_running_loop().time() - t0 >= 0.55
        await c.close()
    run(go())


def test_same_named_files_are_reachable_by_conn_id():
    """Two different files both called 'Untitled': the name is ambiguous (409
    that suggests an id), and either the document id or the conn id picks one."""
    async def go():
        c = await make_client()
        async with FakePlugin(c) as a, FakePlugin(c) as b:
            await hello(a, "Untitled", "dk2m9first")
            await hello(b, "Untitled", "dk2m9second")
            r = await post(c, code="x", target="Untitled")
            assert r.status == 409 and "-T " in (await r.json())["error"]

            conns = {f["conn"] for f in (await (await c.get("/targets")).json())["files"]}
            for conn in conns:
                r = await post(c, code=f"to {conn}", target=conn)
                assert r.status == 200
            assert len(a.seen_codes) == 1 and len(b.seen_codes) == 1

            # The document id survives reconnects, so it is the one to keep.
            r = await post(c, code="by doc", target="dk2m9s")
            assert r.status == 200 and b.seen_codes[-1] == "by doc"
        await c.close()
    run(go())


def test_status_shows_who_is_running_and_waiting():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            jobs = [asyncio.create_task(post(c, code="1", agent="designer"))]
            assert await until(lambda: p.open)  # the designer takes the file first
            jobs.append(asyncio.create_task(post(c, code="2", agent="copywriter")))
            assert await until(lambda: queue_of("doc-a")[1] == ["copywriter"])
            q = (await (await c.get("/status")).json())["files"][0]["queue"]
            assert q["running"]["agent"] == "designer"
            assert q["waiting"] == ["copywriter"]
            await p.release()
            assert await until(lambda: p.open)
            await p.release()
            await asyncio.gather(*jobs)
            q = (await (await c.get("/status")).json())["files"][0]["queue"]
            assert q == {"running": None, "waiting": []}
        await c.close()
    run(go())
