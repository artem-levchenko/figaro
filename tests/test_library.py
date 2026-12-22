"""`figaro ds`: a library's published components and styles, `POST /library` and the kept catalogues.

Figma's REST API is a fake server here: no test reaches api.figma.com. The command goes the whole
way, the CLI to a bridge to that server, but for the answers only an older bridge gives.

    pytest tests/test_library.py
"""
import asyncio
import json
import os
import stat
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import bridge
import bridge_comments
import bridge_library
import catalog
import figaro
from test_bridge import make_client, run

TOKEN = "figd_" + "y" * 30 + "b2d8"
KEY = "L1aaaaaaaaaaaaaaaaaaaa"
KEY2 = "L2bbbbbbbbbbbbbbbbbbbb"
LINK = f"https://www.figma.com/design/{KEY}/UI-Kit?node-id=1-2"
NOBODY = "http://127.0.0.1:9"  # nothing listens there


def frame(page="Buttons", name=None, node=None, **extra):
    out = {"pageId": f"0:{page}", "pageName": page}
    if name:
        out.update(name=name, nodeId=node or "9:9")
    out.update(extra)
    return out


def item(key, name, node=None, description="", **extra):
    """An entry as Figma sends one, with the fields the bridge must drop."""
    return dict({"key": key, "file_key": KEY, "node_id": node or f"5:{key}", "name": name,
                 "description": description, "thumbnail_url": "https://s3/thumb.png",
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z",
                 "user": {"handle": "Dana", "id": "1"}}, **extra)


def variant(key, name, set_node="7:1", set_name="Button", page="Buttons"):
    return item(key, name, containing_frame=frame(page, "Buttons", "2:2",
                                                  containingStateGroup={"nodeId": set_node, "name": set_name}))


BUTTON_SET = item("setbtn", "Button", "7:1", "The main action.\nUse one per screen.",
                  containing_frame=frame("Buttons", "Buttons", "2:2"))
VARIANTS = [variant("vdef", "Type=Secondary, Size=M, State=Default"),
            variant("vhover", "Type=Secondary, Size=M, State=Hover"),
            variant("vprim", "Type=Primary, Size=M, State=Default"),
            variant("vprimh", "Type=Primary, Size=M, State=Hover"),
            variant("vprims", "Type=Primary, Size=S, State=Default")]
COMPONENTS = [item("icon1", "icon/search", containing_frame=frame("Icons")),
              item("icon2", "icon/button", containing_frame=frame("Icons")),
              item("field", "Text field", description="An input with a label",
                   containing_frame=frame("Forms", "Inputs")),
              *VARIANTS]
STYLES = [item("stfill", "Primary/500", style_type="FILL"),
          item("sttext", "Heading/H1", style_type="TEXT", description="Page titles")]


class FakeLibrary:
    """api.figma.com: the three published lists of any file, for one token."""

    def __init__(self, monkeypatch, *, sets=(BUTTON_SET,), components=COMPONENTS, styles=STYLES, token=TOKEN):
        self.token = token
        self.lists = {"component_sets": list(sets), "components": list(components), "styles": list(styles)}
        self.seen = []          # (path, X-Figma-Token)
        self.fail = None        # (status, body, headers) instead of the answer
        self.monkeypatch = monkeypatch
        self.server = None

    async def __aenter__(self):
        app = web.Application()
        app.router.add_get("/v1/files/{key}/meta", self.meta)  # the name, best effort: not one of the lists
        app.router.add_get("/v1/files/{key}/{what}", self.listing)
        self.server = TestServer(app)
        await self.server.start_server()
        self.monkeypatch.setattr(bridge_comments, "API", str(self.server.make_url("")).rstrip("/"))
        return self

    async def __aexit__(self, *exc):
        await self.server.close()

    async def meta(self, request):
        return web.json_response({"status": 404, "err": "Not found"}, status=404)

    async def listing(self, request):
        got = request.headers.get("X-Figma-Token")
        self.seen.append((request.path, got))
        if self.fail:
            status, body, headers = self.fail
            return web.json_response(body, status=status, headers=headers)
        if got != self.token:
            return web.json_response({"status": 401, "err": "Invalid token"}, status=401)
        what = request.match_info["what"]
        return web.json_response({"status": 200, "error": False, "meta": {what: self.lists[what]}})


class Bridge:
    """A bridge on a port of its own with a token given, and the CLI that talks to it."""

    def __init__(self, monkeypatch, capsys):
        self.monkeypatch, self.capsys, self.client = monkeypatch, capsys, None
        self.logs = []  # the bridge's lines: it runs in this process, so they land in stdout too

    async def __aenter__(self):
        self.monkeypatch.setenv("FIGARO_AUTOSTART", "0")
        self.client = await make_client()
        bridge_comments.STATE["token"] = TOKEN
        return self

    async def __aexit__(self, *exc):
        await self.client.close()

    async def post(self, **body):
        r = await self.client.post("/library", json=body)
        return r.status, await r.json()

    def _cli(self, argv):
        self.monkeypatch.setattr(sys, "argv", ["figaro", "--port", str(self.client.server.port), *argv])
        with pytest.raises(SystemExit) as done:
            figaro.main()
        out, err = self.capsys.readouterr()
        self.logs += [line for line in out.splitlines() if line.startswith("[figma]")]
        out = "".join(line for line in out.splitlines(True) if not line.startswith("[figma]"))
        return done.value.code, out, err

    async def ds(self, *argv):
        return await asyncio.get_running_loop().run_in_executor(None, self._cli, ["ds", *argv])


def scenario(monkeypatch, capsys, body, **library):
    async def go():
        async with FakeLibrary(monkeypatch, **library) as figma:
            async with Bridge(monkeypatch, capsys) as b:
                await body(figma, b)
    run(go())


def kept(key=KEY):
    return catalog.path_of(key)


def age_it(seconds, key=KEY):
    data = json.loads(kept(key).read_text(encoding="utf-8"))
    data["read"] -= seconds
    kept(key).write_text(json.dumps(data), encoding="utf-8")


# ─── the route ────────────────────────────────────────────────────────────

def test_the_three_lists_come_joined_and_lean(monkeypatch, capsys):
    async def body(figma, b):
        status, got = await b.post(file=LINK)
        assert status == 200 and got["ok"] and got["fileKey"] == KEY and got["name"] is None
        assert sorted(p.rsplit("/", 1)[1] for p, _ in figma.seen) == ["component_sets", "components", "styles"]
        assert all(p.startswith(f"/v1/files/{KEY}/") and t == TOKEN for p, t in figma.seen)
        [button] = got["sets"]
        assert button == {"key": "setbtn", "name": "Button", "page": "Buttons", "frame": "Buttons",
                          "description": "The main action. Use one per screen.",
                          "variants": [[v["name"], v["key"]] for v in VARIANTS]}
        assert [c["key"] for c in got["components"]] == ["icon1", "icon2", "field"]
        assert got["styles"] == [{"key": "stfill", "name": "Primary/500", "type": "FILL"},
                                 {"key": "sttext", "name": "Heading/H1", "type": "TEXT",
                                  "description": "Page titles"}]
        text = json.dumps(got)
        assert "thumb" not in text and "Dana" not in text and TOKEN not in text

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("group", [
    {"containingComponentSet": {"nodeId": "7:1", "name": "Button"}},
    {"containingStateGroup": {"name": "Button"}},        # no node id: the one set of that name on the page
    {"containingComponentSet": "7:1"},                   # the docs call it a string
    {"containingStateGroup": "Button"},
    {"nodeId": "7:1", "name": "Button"},                 # the set itself as the frame
], ids=["node", "name", "node-text", "name-text", "frame"])
def test_a_variant_finds_its_set_however_figma_says_it(group):
    sets = [item("s", "Button", "7:1", containing_frame=frame())]
    one = item("v", "Size=L", containing_frame=frame(**group))
    got = bridge_library.join(sets, [one], [])
    assert got["sets"][0]["variants"] == [["Size=L", "v"]] and got["components"] == []


def test_a_variant_of_a_set_that_is_not_listed_keeps_its_sets_name():
    got = bridge_library.join([], [variant("v", "Size=L", "8:8", "Chip")], [])
    assert [c["name"] for c in got["components"]] == ["Chip / Size=L"]


def test_two_sets_of_one_name_are_told_apart_by_their_node():
    sets = [item("a", "Card", "1:1", containing_frame=frame()), item("b", "Card", "1:2", containing_frame=frame())]
    got = bridge_library.join(sets, [variant("v", "Size=L", "1:2", "Card")], [])
    assert [s["variants"] for s in got["sets"]] == [[], [["Size=L", "v"]]]


@pytest.mark.parametrize("file", [None, 5, "", "../../me", "K1", "a" * 22 + "\n", "a" * 21 + "/",
                                  "https://example.com/design/" + "a" * 22, ["x"]])
def test_a_file_that_is_no_link_or_key_reaches_nothing(monkeypatch, capsys, file):
    async def body(figma, b):
        status, got = await b.post(file=file)
        assert status == 400 and "link to the library file" in got["error"] and figma.seen == []

    scenario(monkeypatch, capsys, body)


def test_no_token_says_how_to_make_one_and_asks_figma_nothing(monkeypatch, capsys):
    async def body(figma, b):
        bridge_comments.STATE["token"] = None
        status, got = await b.post(file=KEY)
        assert status == 403 and got["needs_token"] and figma.seen == []
        assert "library_content:read" in got["error"] and "Settings → Security" in got["error"]
        code, out, err = await b.ds(LINK)
        assert code == 1 and not out and "library_content:read" in err and not kept().exists()

    scenario(monkeypatch, capsys, body)


def said(status, err, headers=None):
    return status, {"status": status, "err": err}, headers or {}


@pytest.mark.parametrize("answer,status,words,extra", [
    (said(403, "Invalid scope(s): file_comments:read. This endpoint requires the library_content:read scope"),
     403, ["lacks the scope library_content:read", "Settings → Security", "Figma token"], {"needs_scope": True}),
    (said(401, "Invalid scope(s): requires library_content:read"), 403, ["lacks the scope"], {"needs_scope": True}),
    (said(403, "Forbidden"), 403, ["can't open this file", "library_content:read", "Forbidden"], {}),
    (said(404, "Not found"), 409, [f"no file {KEY}", "account can open it", "not a branch"], {}),
    (said(429, "Rate limit", {"Retry-After": "45"}), 429, ["try again in 45 s"], {"retry_after": 45}),
    (said(429, "Rate limit", {"Retry-After": "7200"}), 429, ["try again in 2 h"], {"retry_after": 7200}),
    (said(429, "Rate limit"), 429, ["try again in a minute"], {}),
    (said(400, "Request too large"), 400, ["Request too large"], {}),
    (said(500, "Oops"), 429, ["Figma is busy"], {}),
    ((200, {"meta": {}}, {}), 502, ["didn't answer"], {}),
], ids=["scope", "scope-401", "no-access", "no-file", "429", "429-long", "429-bare", "400", "500", "shape"])
def test_what_figma_refuses_says_what_to_do_and_keeps_the_token(monkeypatch, capsys, answer, status, words, extra):
    async def body(figma, b):
        figma.fail = answer
        got_status, got = await b.post(file=KEY)
        assert got_status == status and got["ok"] is False
        for word in words:
            assert word in got["error"], (word, got["error"])
        assert {k: got.get(k) for k in extra} == extra
        assert bridge_comments.STATE["token"] == TOKEN and bridge_comments.STATE["rejected"] is False
        assert len(figma.seen) == 1  # the first refusal ends it: the other lists would spend the limit
        code, out, err = await b.ds(KEY)
        assert code == 1 and not out and words[0] in err and not kept().exists()
        assert TOKEN not in json.dumps(got) + err

    scenario(monkeypatch, capsys, body)


def test_a_bad_token_is_marked_as_refused(monkeypatch, capsys):
    async def body(figma, b):
        status, got = await b.post(file=KEY)
        assert status == 403 and got["token_rejected"] and "library_content:read" in got["error"]
        assert bridge_comments.STATE["rejected"] is True

    scenario(monkeypatch, capsys, body, token="another")


def test_figma_that_does_not_answer(monkeypatch, capsys):
    async def body(figma, b):
        monkeypatch.setattr(bridge_comments, "API", NOBODY)
        status, got = await b.post(file=KEY)
        assert status == 502 and "didn't answer" in got["error"]

    scenario(monkeypatch, capsys, body)


def test_an_error_that_quotes_the_token_goes_out_without_it(monkeypatch, capsys):
    async def body(figma, b):
        figma.fail = said(400, f"bad request for {TOKEN}")
        _, got = await b.post(file=KEY)
        assert TOKEN not in json.dumps(got) and "bad request for …" in got["error"]

    scenario(monkeypatch, capsys, body)


def test_the_token_is_in_no_output_log_or_file(monkeypatch, capsys):
    async def body(figma, b):
        seen = []
        for argv in ((LINK,), (LINK, "button"), ("button", "--json"), (LINK, "--refresh", "--json")):
            code, out, err = await b.ds(*argv)
            seen.append(out + err)
        figma.fail = said(500, "Oops")
        seen.append("".join((await b.ds(LINK, "--refresh"))[1:]))  # the log line of a failure too
        assert TOKEN not in "".join(seen)
        assert any("HTTP 500" in line for line in b.logs) and TOKEN not in "".join(b.logs)
        files = [p for p in catalog.folder().parent.rglob("*") if p.is_file()]
        assert kept() in files and all(TOKEN not in p.read_text(encoding="utf-8") for p in files)

    scenario(monkeypatch, capsys, body)


def test_the_new_module_is_part_of_the_bridges_code():
    assert any(p.name == "bridge_library.py" for p in bridge._BRIDGE_CODE)


# ─── the command ──────────────────────────────────────────────────────────

def test_a_summary_without_words(monkeypatch, capsys):
    async def body(figma, b):
        code, out, err = await b.ds(LINK)
        assert code == 0 and not err
        assert f'"UI Kit" (key {KEY}), read just now: 1 component set, 3 single components, 2 styles' in out
        assert 'page "Buttons": 1 set\n' in out and 'page "Icons": 2 components' in out
        assert "styles: 1 FILL, 1 TEXT" in out
        assert f'Search: figaro ds "{LINK}" <words>' in out
        assert "setbtn" not in out  # no list

    scenario(monkeypatch, capsys, body)


def test_a_set_is_one_match_and_says_which_variant_fits(monkeypatch, capsys):
    async def body(figma, b):
        code, out, err = await b.ds(LINK, "BUTTON", "primary")
        assert code == 0
        assert out.startswith('1 match in "UI Kit" (read just now):\n')
        assert 'set "Button"  (Buttons)  key setbtn' in out
        assert "axes: Type=Secondary|Primary; Size=M|S; State=Default|Hover" in out
        assert "fits: Type=Primary, Size=M, State=Default  key vprim\n" in out  # the plain one of three
        assert "vhover" not in out and "h.importComp(KEY)" in out and "importStyleByKeyAsync" in out
        _, out, _ = await b.ds(LINK, "button primary s")  # words in one argument too
        assert "Size=S, State=Default  key vprims" in out

    scenario(monkeypatch, capsys, body)


def test_without_a_variant_word_the_plain_variant_is_named(monkeypatch, capsys):
    async def body(figma, b):
        _, out, _ = await b.ds(LINK, "screen")  # in the description only
        assert "variant: Type=Secondary, Size=M, State=Default  key vdef" in out and "fits:" not in out
        assert "The main action. Use one per screen." in out

    scenario(monkeypatch, capsys, body)


def test_every_word_must_be_there_and_names_come_first(monkeypatch, capsys):
    async def body(figma, b):
        _, out, _ = await b.ds(LINK, "button")
        order = [line.split('"')[1] for line in out.splitlines() if '"' in line and "key " in line]
        assert order == ["Button", "icon/button"]
        _, out, _ = await b.ds(LINK, "icons", "search")  # a page and a name
        assert '"icon/search"  (Icons)  key icon1' in out and "icon/button" not in out
        _, out, _ = await b.ds(LINK, "inputs", "label")  # a frame and a description
        assert '"Text field"  (Forms › Inputs)' in out
        _, out, _ = await b.ds(LINK, "h1")
        assert 'style TEXT "Heading/H1"  key sttext' in out
        code, out, _ = await b.ds(LINK, "button", "zebra")
        assert code == 0 and 'nothing in "UI Kit" (read just now) matches "button zebra"' in out

    scenario(monkeypatch, capsys, body)


def test_a_name_match_comes_before_a_description_match():
    cat = {"name": "K", "fileKey": KEY, "sets": [], "styles": [],
           "components": [{"key": "a", "name": "Avatar", "description": "not a card"},
                          {"key": "b", "name": "Card with a long name"}, {"key": "c", "name": "Card"}]}
    assert [f[1]["key"] for f in catalog.search([cat], ["card"])] == ["c", "b", "a"]


def test_limit_and_how_to_see_more(monkeypatch, capsys):
    many = [item(f"i{n}", f"icon/{n:02}", containing_frame=frame("Icons")) for n in range(40)]

    async def body(figma, b):
        _, out, _ = await b.ds(LINK, "icon")
        assert out.startswith('40 matches in "UI Kit" (read just now), the first 30:\n')
        assert out.count("  key i") == 30 and "10 more: add a word, or --limit 40" in out
        _, out, _ = await b.ds(LINK, "icon", "--limit", "2")
        assert out.count("  key i") == 2 and "38 more" in out

    scenario(monkeypatch, capsys, body, sets=[], components=many)


def test_json(monkeypatch, capsys):
    async def body(figma, b):
        code, out, _ = await b.ds(LINK, "primary", "button", "--json")
        data = json.loads(out)
        assert code == 0 and data["ok"] and data["total"] == 1 and data["words"] == ["primary", "button"]
        [match] = data["matches"]
        assert match["kind"] == "set" and match["key"] == "setbtn" and match["library"] == "UI Kit"
        assert match["axes"]["Type"] == ["Secondary", "Primary"]
        assert match["variant"] == {"name": "Type=Primary, Size=M, State=Default", "key": "vprim", "fits": True}
        _, out, _ = await b.ds(LINK, "--json")
        [library] = json.loads(out)["libraries"]
        assert (library["sets"], library["components"], library["styles"]) == (1, 3, 2)
        assert library["pages"]["Icons"] == {"components": 2}

    scenario(monkeypatch, capsys, body)


def test_tee_and_agent_flags_are_taken_and_the_target_is_not_the_library(monkeypatch, capsys):
    async def body(figma, b):
        working = f"https://www.figma.com/design/{KEY2}/Working-file"
        code, out, _ = await b.ds(LINK, "search", "-T", working, "-A", "designer")
        assert code == 0 and "icon1" in out and all(KEY2 not in p for p, _ in figma.seen)
        code, _, err = await b.ds("-T", working)  # no library named: the kept ones
        assert code == 0 and all(KEY2 not in p for p, _ in figma.seen)

    scenario(monkeypatch, capsys, body)


def test_without_a_library_every_kept_one_is_searched(monkeypatch, capsys):
    async def body(figma, b):
        code, out, err = await b.ds("button")
        assert code == 1 and not out and "give its link" in err and figma.seen == []
        code, _, err = await b.ds("K1tooShort")  # not a key: a word to find
        assert code == 1 and "no library is kept" in err and figma.seen == []
        await b.ds(LINK)
        figma.lists["component_sets"], figma.lists["components"] = [], [
            item("other", "Button bar", containing_frame=frame())]
        await b.ds(f"https://www.figma.com/design/{KEY2}/Old-kit")
        asked = len(figma.seen)
        code, out, _ = await b.ds("button")
        assert code == 0 and len(figma.seen) == asked  # both are fresh
        assert "3 matches in 2 libraries" in out
        assert "key setbtn  [UI Kit]" in out and "key other  [Old kit]" in out
        _, out, _ = await b.ds()
        assert f"(key {KEY})" in out and f"(key {KEY2})" in out and "Search: figaro ds <words>" in out

    scenario(monkeypatch, capsys, body)


# ─── the kept catalogue ───────────────────────────────────────────────────

def test_a_fresh_catalogue_is_not_read_again_and_refresh_reads_it(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        assert kept().parent == catalog.folder() and catalog.folder().parent.name == "state"
        await b.ds(KEY, "button")
        assert len(figma.seen) == 3
        figma.lists["components"] = [item("new", "Toggle", containing_frame=frame())]
        _, out, _ = await b.ds(KEY, "toggle", "--refresh")
        assert len(figma.seen) == 6 and "key new" in out
        assert '"UI Kit"' in out  # a key has no name: the one kept stays

    scenario(monkeypatch, capsys, body)


def test_a_day_old_catalogue_is_read_again(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        age_it(catalog.FRESH - 60)
        await b.ds(LINK, "button")
        assert len(figma.seen) == 3
        age_it(120)
        _, out, err = await b.ds(LINK, "button")
        assert len(figma.seen) == 6 and "read just now" in out and not err

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("how", ["busy", "down", "no-token"])
def test_an_old_catalogue_answers_when_it_cannot_be_read(monkeypatch, capsys, how):
    async def body(figma, b):
        await b.ds(LINK)
        age_it(3 * 86400)
        before = kept().read_text(encoding="utf-8")
        if how == "busy":
            figma.fail = said(429, "Rate limit")
        elif how == "down":
            monkeypatch.setattr(bridge_comments, "API", NOBODY)
        else:
            bridge_comments.STATE["token"] = None
        code, out, err = await b.ds(LINK, "button")
        assert code == 0 and "key setbtn" in out and "(read 3 days ago)" in out
        assert '⚠ couldn\'t read "UI Kit" again' in err and "read 3 days ago" in err
        assert kept().read_text(encoding="utf-8") == before
        _, out, _ = await b.ds("button", "--json")
        assert json.loads(out)["warnings"]

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("text", [
    "", "{", "[]", "null", '{"version": 99}',
    json.dumps({"version": 1, "fileKey": KEY, "name": "x", "read": 9e9, "sets": [{}], "components": [],
                "styles": []}),
    json.dumps({"version": 1, "fileKey": KEY, "name": "x", "read": 9e9, "components": [], "styles": [],
                "sets": [{"key": "k", "name": "n", "variants": [["one"]]}]}),
], ids=["empty", "cut", "list", "null", "version", "no-key", "variant"])
def test_a_broken_file_is_read_again(monkeypatch, capsys, text):
    async def body(figma, b):
        kept().parent.mkdir(parents=True)
        kept().write_text(text, encoding="utf-8")
        code, out, _ = await b.ds("button")  # found by its name, with no link
        assert code == 0 and "key setbtn" in out and len(figma.seen) == 3

    scenario(monkeypatch, capsys, body)


def test_a_broken_file_that_cannot_be_read_again_is_named(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        kept(KEY2).write_text("{", encoding="utf-8")
        figma.fail = said(404, "Not found")
        code, out, err = await b.ds("button")
        assert code == 0 and "key setbtn" in out and f"the library {KEY2} is left out" in err

    scenario(monkeypatch, capsys, body)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes")
def test_only_the_user_reads_the_kept_files(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        assert stat.S_IMODE(kept().stat().st_mode) == 0o600
        assert stat.S_IMODE(kept().parent.stat().st_mode) == 0o700
        assert [p.name for p in kept().parent.iterdir()] == [f"{KEY}.json"]  # no part file left

    scenario(monkeypatch, capsys, body)


def test_a_file_that_publishes_nothing_says_so_and_is_not_kept(monkeypatch, capsys):
    async def body(figma, b):
        code, out, err = await b.ds(LINK)
        assert code == 1 and not out and "publishes no components or styles" in err and not kept().exists()
        branch = f"https://www.figma.com/design/{KEY}/branch/{KEY2}/UI-Kit"
        _, _, err = await b.ds(branch)
        assert "give the main file's" in err and f"/v1/files/{KEY2}/styles" in [p for p, _ in figma.seen]

    scenario(monkeypatch, capsys, body, sets=[], components=[], styles=[])


def test_a_library_unpublished_since_leaves_no_catalogue(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        figma.lists = {name: [] for name in figma.lists}
        code, _, err = await b.ds(LINK, "--refresh")
        assert code == 1 and "publishes no" in err and not kept().exists()

    scenario(monkeypatch, capsys, body)


def test_a_library_of_5000_components(monkeypatch, capsys):
    icons = [item(f"{n:040}", f"icon/shape-{n}", containing_frame=frame("Icons", "Set", "3:3")) for n in range(4000)]
    sizes = [variant(f"v{n:039}", f"Size=S{n}", f"6:{n // 10}", f"Chip {n // 10}") for n in range(1000)]
    sets = [item(f"s{n:039}", f"Chip {n}", f"6:{n}", containing_frame=frame()) for n in range(100)]

    async def body(figma, b):
        status, got = await b.post(file=KEY)
        assert status == 200 and len(got["components"]) == 4000
        assert sum(len(s["variants"]) for s in got["sets"]) == 1000
        assert len(json.dumps(got)) < len(json.dumps(figma.lists)) / 3
        t0 = time.monotonic()
        code, out, _ = await b.ds(LINK, "shape-3999")
        assert code == 0 and "1 match in" in out and time.monotonic() - t0 < 20
        _, out, _ = await b.ds(LINK)
        assert "100 component sets, 4000 single components" in out and len(out.splitlines()) < 10

    scenario(monkeypatch, capsys, body, sets=sets, components=icons + sizes, styles=[])


def test_the_name_of_a_file_open_with_figaro_is_used(monkeypatch, capsys):
    from test_exec import FakePlugin

    async def body(figma, b):
        async with FakePlugin(b.client, name="Design system", key=KEY):
            await b.ds(KEY)
            assert json.loads(kept().read_text(encoding="utf-8"))["name"] == "Design system"

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("answer", [(404, {"ok": False, "error": "404: Not Found"})])
def test_an_older_bridge_has_no_ds(monkeypatch, capsys, answer):
    monkeypatch.setattr(figaro, "_request", lambda *a, **k: answer)
    monkeypatch.setattr(sys, "argv", ["figaro", "ds", LINK])
    with pytest.raises(SystemExit) as done:
        figaro.main()
    err = capsys.readouterr().err
    assert done.value.code == 1
    assert "older than `figaro ds`" in err and "restart it" in err and "start-bridge" in err


def test_a_link_that_is_no_file_is_not_searched_for(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["figaro", "ds", "https://www.figma.com/files/team/1"])
    with pytest.raises(SystemExit) as done:
        figaro.main()
    assert "not a link to a Figma file" in str(done.value)


# ─── True/False axes ──────────────────────────────────────────────────────

FLAGS = [["State=Default, Disabled=False, Has icon=No", "plain"],
         ["State=Default, Disabled=True, Has icon=No", "off"],
         ["State=Default, Disabled=False, Has icon=Yes", "icon"],
         ["State=Hover, Disabled=False, Has icon=No", "hover"],
         ["State=Disabled, Disabled=False, Has icon=No", "state"]]


def fits(words, variants):
    cat = {"name": "K", "fileKey": KEY, "components": [], "styles": [],
           "sets": [{"key": "s", "name": "Button", "variants": variants}]}
    [(_, _, variant_, chosen, _)] = catalog.search([cat], words.split())
    return variant_[1], chosen


@pytest.mark.parametrize("words,variants,want", [
    ("button disabled", FLAGS[:4], ("off", True)),        # an axis's name: its True, not its False
    ("button icon", FLAGS, ("icon", True)),               # …its Yes, not its No
    ("button disabled", FLAGS, ("state", True)),          # a value wins as before
    ("button hover", FLAGS, ("hover", True)),
    ("button", FLAGS, ("plain", False)),                  # no word about an axis
    ("button true", FLAGS, ("off", True)),
    ("button loading", [["Loading=Off", "no"], ["Loading=On", "yes"]], ("yes", True)),
    ("button loading", [["Loading=False", "no"]], ("no", False)),  # nothing is on: not said to fit
], ids=["name-true", "name-yes", "value-wins", "value", "none", "true", "on-off", "only-false"])
def test_the_name_of_a_true_false_axis_means_its_true(words, variants, want):
    assert fits(words, variants) == want


# ─── a word or a key ──────────────────────────────────────────────────────

WORD = "NavigationBarComponent"  # 22 letters, as long as a file key


def test_a_word_as_long_as_a_key_is_searched_for(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        asked = len(figma.seen)
        code, out, err = await b.ds(WORD)
        assert code == 0 and f'matches "{WORD}"' in out and len(figma.seen) == asked

    scenario(monkeypatch, capsys, body)


def test_a_key_without_a_digit_is_a_key_once_it_is_kept(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(f"https://www.figma.com/design/{WORD}/Kit")
        asked = len(figma.seen)
        code, out, _ = await b.ds(WORD, "button")
        assert code == 0 and "key setbtn" in out and len(figma.seen) == asked

    scenario(monkeypatch, capsys, body)


# ─── what is kept and for how long ────────────────────────────────────────

def unused(days, key):
    then = time.time() - days * 86400
    os.utime(kept(key), (then, then))


def test_a_catalogue_unused_for_90_days_goes_when_another_is_saved(monkeypatch, capsys):
    third = "L3cccccccccccccccccccc"

    async def body(figma, b):
        await b.ds(KEY2)
        await b.ds(third)
        unused(91, KEY2)
        unused(91, third)
        await b.ds(third, "button")  # used: its time is now, so it stays
        await b.ds(KEY)
        assert [kept(k).exists() for k in (KEY, KEY2, third)] == [True, False, True]

    scenario(monkeypatch, capsys, body)


def test_a_search_of_all_keeps_every_one_it_searches(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(KEY)
        await b.ds(KEY2)
        age_it(2 * 86400, KEY)  # the first one read is stale: it is saved during the search
        unused(91, KEY)
        unused(91, KEY2)
        code, out, _ = await b.ds("button")
        assert code == 0 and "in 2 libraries" in out and kept(KEY2).exists()

    scenario(monkeypatch, capsys, body)


# ─── when it cannot be read ───────────────────────────────────────────────

def test_an_older_bridge_and_an_old_catalogue_say_to_restart_it(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        age_it(2 * 86400)
        monkeypatch.setattr(figaro, "_request", lambda *a, **k: (404, {"ok": False, "error": "404: Not Found"}))
        code, out, err = await b.ds(LINK, "button")
        assert code == 0 and "key setbtn" in out
        assert "older than `figaro ds`" in err and "restart it" in err and "start-bridge" in err
        _, out, _ = await b.ds(LINK, "button", "--json")
        assert "start-bridge" in json.loads(out)["warnings"][0]

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("how", ["figma", "bridge"])
def test_after_no_answer_the_other_old_catalogues_are_not_asked_about(monkeypatch, capsys, how):
    third = "L3cccccccccccccccccccc"

    async def body(figma, b):
        for key in (KEY, KEY2, third):
            await b.ds(key)
            age_it(2 * 86400, key)
        asked = []
        real = figaro._request

        def request(method, path, payload=None, timeout=65, on_logs=None):
            asked.append(path)
            if how == "bridge":
                return 0, {"ok": False, "error": "request timed out"}
            return real(method, path, payload, timeout, on_logs)

        monkeypatch.setattr(figaro, "_request", request)
        monkeypatch.setattr(bridge_comments, "API", NOBODY)
        code, out, err = await b.ds("button")
        assert code == 0 and asked == ["/library"] and "in 3 libraries" in out
        assert err.count("couldn't read") == 3

    scenario(monkeypatch, capsys, body)


def test_a_refusal_for_one_library_does_not_stop_the_others(monkeypatch, capsys):
    async def body(figma, b):
        for key in (KEY, KEY2):
            await b.ds(key)
            age_it(2 * 86400, key)
        asked = len(figma.seen)
        figma.fail = said(404, "Not found")
        await b.ds("button")
        assert len(figma.seen) == asked + 2

    scenario(monkeypatch, capsys, body)


def test_every_text_that_names_a_new_tokens_scopes_names_the_librarys():
    for text in (bridge_comments.WRITE_REFUSED, bridge_comments.FAILS["rejected"][1], bridge_library.SCOPES):
        assert "library_content:read" in text and "file_versions:read" in text


# ─── flags among the words ────────────────────────────────────────────────

FLAG_CASES = {"limit": (["--limit", "7"], "limit", 7), "limit-equals": (["--limit=7"], "limit", 7),
              "json": (["--json"], "json", True), "refresh": (["--refresh"], "refresh", True),
              "target": (["-T", "Draft"], "target", "Draft"), "agent": (["-A", "me"], "agent", "me")}


@pytest.mark.parametrize("place", [0, 1, 2, 3], ids=["before", "after-library", "between-words", "after"])
@pytest.mark.parametrize("case", list(FLAG_CASES))
def test_a_flag_goes_anywhere_among_the_words(monkeypatch, case, place):
    flag, name, want = FLAG_CASES[case]
    words = [KEY, "button", "primary"]
    got = []
    monkeypatch.setitem(figaro.DISPATCH, "ds", lambda args: got.append(args) or 0)
    monkeypatch.setattr(sys, "argv", ["figaro", "ds", *words[:place], *flag, *words[place:]])
    with pytest.raises(SystemExit) as done:
        figaro.main()
    assert done.value.code == 0
    assert got[0].words == words and getattr(got[0], name) == want


def test_several_flags_between_the_words_reach_the_search(monkeypatch, capsys):
    async def body(figma, b):
        await b.ds(LINK)
        code, out, _ = await b.ds(LINK, "--refresh", "button", "--json", "primary", "--limit", "1", "-A", "me")
        data = json.loads(out)
        assert code == 0 and data["words"] == ["button", "primary"] and len(data["matches"]) == 1
        assert len(figma.seen) == 6  # read again

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("argv", [["ds", KEY, "--bogus", "button"], ["ds", KEY, "--json", "button", "--bogus"],
                                  ["sel", "button"], ["rm", "1:2", "--raw", "--bogus"]],
                         ids=["between", "after", "another-command", "another-flag"])
def test_what_is_no_word_is_still_refused(monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", ["figaro", *argv])
    with pytest.raises(SystemExit) as done:
        figaro.main()
    assert done.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err


# ─── a tie between variants ───────────────────────────────────────────────

ICONS = [["Type=Secondary, State=Default, Mini=True, Icon only=True", "mini"],
         ["Type=Secondary, State=Default, Mini=False, Icon only=True", "full"],
         ["Type=Secondary, State=Default, Mini=False, Icon only=False", "text"]]


@pytest.mark.parametrize("words,variants,want", [
    ("button icon only", ICONS, "full"),           # Mini, which nobody asked for, is off
    ("button icon only", ICONS[:1], "mini"),       # …unless no such variant is listed
    ("button icon only mini", ICONS, "mini"),      # asked for: on
    ("button", ICONS, "text"),                     # no word about an axis: the most switched off
    ("button icon only", [["State=Hover, Mini=False, Icon only=True", "hover"],
                          ["State=Default, Mini=True, Icon only=True", "rest"]], "rest"),  # Default first
], ids=["unasked-off", "only-listed", "asked", "plain", "default-first"])
def test_a_tie_goes_to_the_variant_with_more_switched_off(words, variants, want):
    assert fits(words, variants)[0] == want
