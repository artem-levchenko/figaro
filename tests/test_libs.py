"""`figaro libs`: the libraries a file uses, what of them is dead or foreign, and what waits to be
published.

The two scripts run by node on a stub of Figma. The command goes through figaro.main to a bridge
whose Figma REST API is a fake server, and its script runs on the same stub.

    pytest tests/test_libs.py
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import bridge_comments
import bridge_library
import catalog
import figaro
import library_report
from test_bridge import make_client, run
from test_library import KEY, TOKEN, Bridge

LIB = "L1aaaaaaaaaaaaaaaaaaaa"   # the library the buttons come from
OTHER = "L2bbbbbbbbbbbbbbbbbbbb"
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

# ─── a stub of Figma ──────────────────────────────────────────────────────

STUB = r"""
// through stdin: Windows cuts a command line at 32767 characters
const [code, spec] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const MIXED = Symbol("mixed");
const all = {};
const asked = [];
let flying = 0, most = 0;  // publish statuses asked and not answered yet
const answer = (status) => {
  if (status === "HANG") return new Promise(() => {});
  most = Math.max(most, ++flying);
  const later = spec.statusDelay ? (f) => setTimeout(f, spec.statusDelay) : setImmediate;
  return new Promise((yes, no) => later(() => {
    flying--;
    if (status === "FAIL") no(new Error("nope"));
    else yes(status || "UNPUBLISHED");
  }));
};
const build = (s, parent) => {
  const n = Object.assign({}, s);
  n.parent = parent;
  all[n.id] = n;
  for (let p = parent; p; p = p.parent) if (p.type === "INSTANCE" && s.visible === false) n.unseen = true;
  for (const k of Object.keys(n)) if (n[k] === "MIXED") n[k] = MIXED;
  if (s.children) n.children = s.children.map((c) => build(c, n));
  if (n.type === "PAGE" && (s.unloaded || s.slow)) {
    const kids = n.children;
    let loaded = false;
    Object.defineProperty(n, "children", { get: () => {
      if (!loaded) throw new Error("the page is not loaded");
      return kids;
    } });
    n.loadAsync = () => new Promise((r) => setTimeout(() => { loaded = true; r(); }, s.slow || 0));
  }
  if (n.type === "TEXT") n.getStyledTextSegments = () => n.segments || [];
  if (n.type === "INSTANCE") n.getMainComponentAsync = async () => all[n.main] || null;
  n.getPublishStatusAsync = () => { asked.push(n.name); return answer(n.status); };
  n.findAllWithCriteria = (q) => {
    const out = [];
    const go = (m) => {
      for (const c of m.children || []) {
        if (q.types.includes(c.type)) out.push(c);
        go(c);
      }
    };
    go(n);
    return out;
  };
  return n;
};
const root = { id: "0:0", name: "Draft", type: "DOCUMENT", parent: null };
for (const s of spec.library || []) build(s, null);  // on no page: remote, or deleted
root.children = (spec.pages || []).map((p) => build(p, root));
const styles = spec.styles || {}, variables = spec.variables || {}, collections = spec.collections || {};
const own = (o) => Object.assign({ getPublishStatusAsync: () => { asked.push(o.name); return answer(o.status); } }, o);
const local = spec.local || {};
// Figma says hiddenFromPublishing of every copy from a library, a published one too
const copy = (o) => (o ? Object.assign({}, o, o.remote && { hiddenFromPublishing: true }) : null);
const figma = {
  skipInvisibleInstanceChildren: !!spec.skip,
  mixed: MIXED, fileKey: "KEY", root,
  get currentPage() { return root.children[0]; },
  getNodeById: (id) => (all[id] && !(figma.skipInvisibleInstanceChildren && all[id].unseen) ? all[id] : null),
  getStyleByIdAsync: async (id) => (styles[id] ? styles[id] : null),
  variables: {
    getVariableByIdAsync: async (id) => copy(variables[id]),
    getVariableCollectionByIdAsync: async (id) => copy(collections[id]),
    getLocalVariableCollectionsAsync: async () => (local.collections || []).map(own),
    getLocalVariablesAsync: async () => (local.variables || []).map(own),
  },
  getLocalPaintStylesAsync: async () => (local.paint || []).map(own),
  getLocalTextStylesAsync: async () => (local.text || []).map(own),
  getLocalEffectStylesAsync: async () => (local.effect || []).map(own),
  getLocalGridStylesAsync: async () => (local.grid || []).map(own),
  teamLibrary: {
    getAvailableLibraryVariableCollectionsAsync: () => spec.enabled === "HANG" ? new Promise(() => {})
      : spec.enabled === "FAIL" ? Promise.reject(new Error("request failed"))
      : Promise.resolve(spec.enabled || []),
  },
};
if (spec.selection) root.children[0].selection = spec.selection.map((i) => all[i]);
else if (root.children[0]) root.children[0].selection = [];
const began = Date.now();
const h = {
  ck: () => {  // the plugin's throws once the script's deadline has passed
    if (spec.deadline && Date.now() - began > spec.deadline) throw new Error("the script ran out of time");
    return true;
  },
  resolve: async (id) => {
    if (!all[id]) throw new Error("no node " + id);
    return all[id];
  },
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction("figma", "h", '"use strict";\n' + code)(figma, h)
  .then((r) => ({ r }), (e) => ({ error: String(e.message) }))
  .then((got) => {
    console.log(JSON.stringify(Object.assign(got, { skip: figma.skipInvisibleInstanceChildren, asked, most })));
    process.exit(0);
  });
"""


def stub_run(code, spec):
    out = subprocess.run(["node", "-e", STUB], input=json.dumps([code, spec]), capture_output=True,
                         text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def script(spec, scope="page", budget=60000, **kw):
    got = stub_run(library_report.uses_code(scope, budget, **kw), spec)
    assert "r" in got, got
    return got["r"]


def publish(spec, budget=60000, **kw):
    got = stub_run(library_report.publish_code(budget, **kw), spec)
    assert "r" in got, got
    return got


# ─── a file that takes from libraries ─────────────────────────────────────

def node(id, name, type="FRAME", **kw):
    return dict({"id": id, "name": name, "type": type}, **kw)


def var(id):
    return {"type": "VARIABLE_ALIAS", "id": id}


def fill(v):
    return {"type": "SOLID", "boundVariables": {"color": var(v)}}


def bound(*names):
    return {"fills": [fill(v) for v in names], "boundVariables": {"fills": [var(v) for v in names]}}


def remote_comp(id, name, key, **kw):
    return node(id, name, "COMPONENT", key=key, remote=True, **kw)


def button_set():
    """A remote set whose variant holds an icon and a layer bound to a variable of its own."""
    return node("R:set", "Button", "COMPONENT_SET", key="setbtn", remote=True, children=[
        remote_comp("R:m", "Size=M", "vmed", children=[
            node("R:bg", "Bg", "RECTANGLE", **bound("V:inherited")),
            node("R:icon-in", "icon", "INSTANCE", main="R:icon"),
        ]),
    ])


def design():
    """Page 1 takes from libraries in every way a layer can; page 2 holds a local component."""
    button = node("1:10", "Button", "INSTANCE", main="R:m",
                  overrides=[{"id": "I1:10;bg", "overriddenFields": ["fills"]}], children=[
                      node("I1:10;bg", "Bg", "RECTANGLE", **bound("V:old")),
                      node("I1:10;icon", "icon", "INSTANCE", main="R:icon"),       # as the library has it
                      node("I1:10;swap", "icon swapped", "INSTANCE", main="R:swap"),
                  ])
    card = node("1:20", "Card instance", "INSTANCE", main="L:card", overrides=[], children=[
        node("I1:20;a", "Bg", "RECTANGLE"), node("I1:20;b", "star", "INSTANCE", main="R:icon")])
    screen = node("1:1", "Screen", children=[
        node("1:2", "Old bg", "RECTANGLE", strokeStyleId="S:primary", **bound("V:old")),
        node("1:3", "Internal", "RECTANGLE", **bound("V:hidden")),
        node("1:4", "Tokened", "RECTANGLE", **bound("V:token", "V:local")),
        node("1:5", "Title", "TEXT", fills="MIXED", textStyleId="MIXED", fillStyleId="", segments=[
            {"textStyleId": "S:h1", "fillStyleId": "", "fills": [fill("V:token2")], "boundVariables": {}},
            {"textStyleId": "S:local", "fillStyleId": "", "fills": [], "boundVariables": {}}]),
        button, card,
        node("1:30", "Ghost", "INSTANCE", main="L:gone", children=[]),
        node("1:40", "Toast", "INSTANCE", main="R:toast", children=[]),
    ])
    component = node("2:1", "Card", "COMPONENT", key="localcard", remote=False, children=[
        node("2:2", "Card bg", "RECTANGLE", **bound("V:old")),
        node("2:3", "star", "INSTANCE", main="R:icon"),
    ])
    component["id"] = "L:card"
    return {
        "pages": [{"id": "0:1", "name": "Page 1", "type": "PAGE", "children": [screen]},
                  {"id": "0:2", "name": "Parts", "type": "PAGE", "unloaded": True, "children": [component]}],
        "library": [button_set(), remote_comp("R:icon", "icon/search", "icon1"),
                    remote_comp("R:swap", "icon/star", "icon2"), remote_comp("R:toast", "Toast", "toast1"),
                    node("L:gone", "Old header", "COMPONENT", key="localgone", remote=False, children=[])],
        "styles": {"S:primary": {"key": "stfill", "name": "Primary/500", "remote": True, "type": "PAINT"},
                   "S:h1": {"key": "sth1", "name": "Heading/H1", "remote": True, "type": "TEXT"},
                   "S:local": {"key": "stlocal", "name": "Mine", "remote": False, "type": "TEXT"}},
        "variables": {
            "V:old": {"name": "old/bg", "remote": True, "variableCollectionId": "C:old"},
            "V:hidden": {"name": "inner", "remote": True, "variableCollectionId": "C:hid"},
            "V:token": {"name": "color/fg", "remote": True, "variableCollectionId": "C:tok"},
            "V:token2": {"name": "color/bg", "remote": True, "variableCollectionId": "C:tok"},
            "V:inherited": {"name": "never counted", "remote": True, "variableCollectionId": "C:old"},
            "V:local": {"name": "mine", "remote": False, "variableCollectionId": "C:mine"},
        },
        "collections": {"C:old": {"key": "colold", "name": "Legacy", "remote": True},
                        "C:hid": {"key": "colhid", "name": "_internal", "remote": True},
                        "C:tok": {"key": "coltok", "name": "Theme", "remote": True}},
        "enabled": [{"key": "coltok", "name": "Theme", "libraryName": "Tokens"}],
    }


def by_name(items):
    return {i["name"]: i for i in items}


def layers(item):
    return [a["name"] for a in item["at"]]


@needs_node
def test_a_page_s_layers_give_components_styles_and_variables():
    got = script(design())
    assert got["scope"] == {"type": "page", "id": "0:1", "name": "Page 1"}
    assert got["stopped"] is None and got["pagesLeft"] == [] and got["enabledError"] is None
    comps = by_name(got["components"])
    # the set's variant, the swapped icon, the toast, the icon of the local card and the deleted one;
    # the icon the library's button holds by itself is the library's
    assert sorted(comps) == ["Old header", "Size=M", "Toast", "icon/search", "icon/star"]
    assert comps["Size=M"]["set"] == {"key": "setbtn", "name": "Button"} and comps["Size=M"]["remote"]
    assert comps["Old header"]["noPage"] and layers(comps["Old header"]) == ["Ghost"]
    assert comps["icon/search"]["layers"] == 1 and layers(comps["icon/search"]) == ["star"]  # in the card
    assert layers(comps["icon/star"]) == ["icon swapped"]
    assert sorted(s["name"] for s in got["styles"]) == ["Heading/H1", "Primary/500"]  # no local one
    groups = by_name(got["collections"])
    assert sorted(groups) == ["Legacy", "Theme", "_internal"]
    # the override of the button, the rectangle, and the local card's own layer, on another page
    assert sorted(layers(groups["Legacy"])) == ["Bg", "Card bg", "Old bg"]
    assert groups["Legacy"]["variables"] == ["old/bg"]  # not the one the library's button holds
    assert groups["Theme"]["variables"] == ["color/fg", "color/bg"] and groups["Theme"]["layers"] == 2
    assert got["enabled"] == [{"key": "coltok", "name": "Theme", "library": "Tokens"}]


@needs_node
def test_what_a_library_component_holds_is_not_counted_but_its_overrides_are():
    spec = design()
    button = spec["pages"][0]["children"][0]["children"][4]
    button["overrides"] = []
    got = script(spec)
    assert "Bg" not in layers(by_name(got["collections"])["Legacy"])
    assert "icon/star" in by_name(got["components"])  # a swap is not an override Figma lists
    button["overrides"] = [{"id": "I1:10;bg", "overriddenFields": ["name"]}]  # its fill is still the library's
    assert "Bg" not in layers(by_name(script(spec)["collections"])["Legacy"])
    button["overrides"] = [{"id": "I1:10;bg", "overriddenFields": ["fills"]}]
    assert "Bg" in layers(by_name(script(spec)["collections"])["Legacy"])


@needs_node
def test_a_swapped_instance_s_own_insides_are_the_library_s():
    spec = design()
    spec["library"].append(node("R:outer", "Menu", "COMPONENT", key="menu", remote=True, children=[
        node("R:dot-in", "dot", "INSTANCE", main="R:dot")]))
    spec["library"].append(remote_comp("R:dot", "dot", "dot1"))
    spec["pages"][0]["children"][0]["children"][4]["children"].append(
        node("I1:10;menu", "menu", "INSTANCE", main="R:outer",
             children=[node("I1:10;dot", "dot", "INSTANCE", main="R:dot")]))
    got = script(spec)
    assert "Menu" in by_name(got["components"]) and "dot" not in by_name(got["components"])


@needs_node
def test_a_layer_and_the_whole_file_and_the_selection():
    spec = design()
    got = script(spec, "1:3")
    assert got["scope"]["type"] == "layer" and [g["name"] for g in got["collections"]] == ["_internal"]
    spec["pages"][1]["children"].append(node("2:9", "Loose", "RECTANGLE", **bound("V:hidden")))
    got = script(spec, "file")
    assert got["scope"] == {"type": "file"}
    assert by_name(got["components"])["icon/search"]["layers"] == 1
    assert "Loose" in layers(by_name(got["collections"])["_internal"])  # its page was loaded
    spec["selection"] = ["1:2", "1:3"]
    got = script(spec, "sel")
    assert got["scope"] == {"type": "selection"}
    assert sorted(g["name"] for g in got["collections"]) == ["Legacy", "_internal"]
    spec["selection"] = []
    assert "nothing is selected" in stub_run(library_report.uses_code("sel", 60000), spec)["error"]


@needs_node
def test_a_variable_that_is_gone_is_told():
    spec = design()
    del spec["variables"]["V:old"]
    got = script(spec, "1:2")
    [group] = got["collections"]
    assert group["missing"] and group["variables"] == ["V:old"] and layers(group) == ["Old bg"]


@needs_node
def test_hidden_layers_are_read_and_the_flag_is_put_back():
    spec = design()
    spec["skip"] = True
    button = spec["pages"][0]["children"][0]["children"][4]
    button["children"].append(node("I1:10;off", "Off", "RECTANGLE", visible=False, **bound("V:hidden")))
    button["overrides"].append({"id": "I1:10;off", "overriddenFields": ["fills"]})
    got = stub_run(library_report.uses_code("page", 60000), spec)
    assert got["skip"] is True
    assert "Off" in layers(by_name(got["r"]["collections"])["_internal"])


@needs_node
def test_the_layer_limit_and_the_time_say_what_was_left():
    spec = design()
    got = script(spec, "file", max_layers=3)
    assert got["stopped"] == "layers" and got["layers"] <= 3 and got["pagesLeft"] == ["Page 1", "Parts"]
    spec["pages"].append({"id": "0:3", "name": "Far", "type": "PAGE", "children": []})
    got = script(spec, "file", budget=-1)
    assert got["stopped"] == "time" and got["layers"] == 0 and got["pagesLeft"] == ["Page 1", "Parts", "Far"]
    got = script(spec, "page", max_layers=2)
    assert got["stopped"] == "layers" and got["pagesLeft"] == []


@needs_node
@pytest.mark.parametrize("enabled,said", [("HANG", "no answer in 0.05 s"), ("FAIL", "request failed")])
def test_a_library_request_that_does_not_answer_leaves_the_rest(enabled, said):
    spec = design()
    spec["enabled"] = enabled
    started = time.monotonic()
    got = script(spec, library_wait=50)
    assert got["enabled"] is None and got["enabledError"] == said and got["components"]
    assert time.monotonic() - started < 20


# ─── what the report makes of it ──────────────────────────────────────────

def built(spec, scope="page", answers=None, listed=None, names=None):
    now = time.time()
    return library_report.build(script(spec, scope), answers or {}, listed or {}, names or {}, now)


def known(gone=(), **files):
    """The answers kept: key -> file, or gone."""
    now = time.time()
    out = {f"{what}:{key}": {"file": f, "at": now} for what, keys in
           (("components", ("vmed", "icon1", "icon2", "toast1")), ("styles", ("stfill", "sth1")))
           for key in keys for f in [files.get(key)] if f}
    for what, key in gone:
        out[f"{what}:{key}"] = {"gone": True, "at": now}
    return out


@needs_node
def test_libraries_are_named_and_counted():
    everything = dict(vmed=LIB, icon1=LIB, icon2=OTHER, toast1=LIB, stfill=LIB, sth1=LIB)
    libraries, problems, unjudged = built(design(), answers=known(**everything),
                                          names={LIB: "Core UI", OTHER: "Tokens"})
    assert unjudged == 0
    core, tokens, unknown = libraries
    assert core == {"name": "Core UI", "fileKey": LIB, "components": 3, "styles": 2, "variables": 0,
                    "collections": [], "enabled": None}
    # the library of the variables has the name of a file that keys are from: one entry, and enabled
    assert tokens == {"name": "Tokens", "fileKey": OTHER, "components": 1, "styles": 0, "variables": 2,
                      "collections": ["Theme"], "enabled": True}
    assert unknown["unknown"] and unknown["variables"] == 2 and unknown["components"] == 0


@needs_node
def test_a_key_nothing_places_is_library_unknown():
    libraries, _, unjudged = built(design())
    assert unjudged == 6  # vmed, icon1, icon2, toast1, two styles
    assert [x["name"] for x in libraries] == ["Tokens", None]
    assert (libraries[1]["components"], libraries[1]["styles"]) == (4, 2)


@needs_node
def test_problems_are_what_is_dead_or_foreign():
    _, problems, _ = built(design(), answers=known(gone=[("components", "toast1"), ("components", "vmed"),
                                                         ("styles", "sth1")]))
    kinds = [p["kind"] for p in problems]
    assert kinds == ["hidden", "deleted", "unpublished", "unpublished", "unpublished", "foreign"]
    hidden, *said = [p["text"] for p in problems]
    assert said[0] == 'local component "Old header" was deleted (it is on no page) but is still used'
    assert said[1] == 'component "Button" (variant "Size=M") is published no more, or was never in a library REST can see'
    assert said[2] == 'component "Toast" is published no more, or was never in a library REST can see'
    assert said[3] == 'style "Heading/H1" is published no more, or was never in a library REST can see'
    assert said[4] == '1 variable of collection "Legacy" (old/bg): in no enabled library'
    assert hidden == ('maybe hidden collections of an enabled library: 1 collection with 1 variable on 1 layer '
                      '("_internal")')
    foreign = problems[5]
    assert foreign["count"] == 3 and len(foreign["layers"]) == 3


@needs_node
def test_a_hidden_component_that_figma_has_not_is_not_called_dead():
    spec = design()
    spec["library"][3]["name"] = "_Toast base"
    _, problems, _ = built(spec, answers=known(gone=[("components", "toast1")]))
    [hidden] = [p for p in problems if p["kind"] == "hidden" and p["names"] == ["_Toast base"]]
    assert hidden["text"] == 'not published, maybe hidden parts of a library: 1 component on 1 layer ("_Toast base")'
    assert not any(p["kind"] == "unpublished" and "_Toast" in p["text"] for p in problems)


@needs_node
def test_a_hung_team_library_judges_no_variable():
    spec = design()
    spec["enabled"] = "FAIL"
    libraries, problems, _ = built(spec)
    assert [p["kind"] for p in problems] == ["deleted"]
    assert libraries[-1]["variables"] == 4


def test_at_most_thirty_lines_and_three_layers_a_problem():
    lines = [f"line {i}" for i in range(50)]
    assert library_report._capped(lines, False)[-1] == "  … 20 more (--all)"
    assert len(library_report._capped(lines, False)) == 31 and library_report._capped(lines, True) == lines
    p = library_report._problem("x", "x", [{"at": [{"id": f"1:{i}", "name": "a"} for i in range(3)],
                                            "ids": [3 * n + i for i in range(3)]} for n in range(3)])
    assert len(p["layers"]) == 3 and p["count"] == 9
    assert library_report._problem_line(p).endswith('"a" 1:2 +6 layers more')


# ─── what to ask ──────────────────────────────────────────────────────────

def a_comp(key, n=1, set_key=None, name=None):
    out = {"key": key, "name": name or key, "remote": True, "layers": n}
    if set_key:
        out["set"] = {"key": set_key, "name": set_key}
    return out


def test_one_key_of_each_thing_goes_first_then_the_rest_then_the_old_ones():
    groups = library_report._groups([a_comp("a", 1, "s"), a_comp("b", 5, "s"), a_comp("c", 2),
                                     a_comp("old", 9)])
    now = time.time()
    answers = {"components:old": {"file": LIB, "at": now - 3 * 86400}}
    plan = library_report.plan(groups, [{"key": "st", "layers": 4}], answers, {}, now)
    assert plan == [("components", "b"), ("styles", "st"), ("components", "c"), ("components", "a"),
                    ("components", "old")]


def test_a_fresh_answer_is_not_asked_and_published_no_more_is_after_a_day():
    now = time.time()
    groups = library_report._groups([a_comp("a"), a_comp("b"), a_comp("c")])
    answers = {"components:a": {"file": LIB, "at": now}, "components:b": {"gone": True, "at": now - 100},
               "components:c": {"gone": True, "at": now - 2 * 86400}}
    assert library_report.plan(groups, [], answers, {}, now) == [("components", "c")]


def test_the_catalogues_ds_read_place_keys():
    catalog.save({"version": 1, "fileKey": LIB, "name": "UI Kit", "read": time.time(),
                  "sets": [{"key": "setbtn", "name": "Button", "variants": [["Size=M", "vmed"]]}],
                  "components": [{"key": "icon1", "name": "i"}], "styles": [{"key": "stfill", "name": "s"}]})
    keys, names = library_report._listed()
    assert names == {LIB: "UI Kit"}
    assert {k for k, _ in keys} == {"components", "styles"}
    assert keys["components", "vmed"][0] == keys["styles", "stfill"][0] == LIB
    groups = library_report._groups([a_comp("vmed", set_key="setbtn"), a_comp("icon1")])
    assert library_report.plan(groups, [{"key": "stfill", "layers": 1}], {}, keys, time.time()) == []


def test_the_kept_answers_are_private_and_a_broken_file_is_nothing():
    catalog.keep_keys({"components:a": {"file": LIB, "at": 1.0}})
    catalog.keep_keys({"styles:b": {"gone": True, "at": 2.0}})
    assert set(catalog.key_answers()) == {"components:a", "styles:b"}
    assert catalog.kept() == []  # not a catalogue
    if sys.platform != "win32":
        assert catalog.keys_path().stat().st_mode & 0o777 == 0o600
    catalog.keys_path().write_text("{", encoding="utf-8")
    assert catalog.key_answers() == {}


# ─── the command, to a bridge with a fake Figma ───────────────────────────

class FakeAssets:
    """api.figma.com: `GET /v1/components/:key` and `/v1/styles/:key`."""

    def __init__(self, monkeypatch, files):
        self.files = files  # key -> file key; missing: 404
        self.seen = []
        self.names = {}     # file key -> name, for /meta
        self.named = []
        self.meta_fail = (403, "Invalid scope(s): requires file_metadata:read")  # with no names
        self.closed = set()  # keys in files the account can't open
        self.flying = self.most = 0
        self.fail = None    # (status, message, headers)
        self.fail_after = 0
        self.monkeypatch = monkeypatch

    async def __aenter__(self):
        app = web.Application()
        app.router.add_get("/v1/files/{key}/meta", self.meta)
        app.router.add_get("/v1/{what}/{key}", self.one)
        self.server = TestServer(app)
        await self.server.start_server()
        self.monkeypatch.setattr(bridge_comments, "API", str(self.server.make_url("")).rstrip("/"))
        return self

    async def __aexit__(self, *exc):
        await self.server.close()

    async def meta(self, request):
        key = request.match_info["key"]
        assert request.headers.get("X-Figma-Token") == TOKEN
        self.named.append(key)
        if key not in self.names:
            status, message = self.meta_fail
            return web.json_response({"status": status, "err": message}, status=status)
        return web.json_response({"file": {"name": self.names[key], "editorType": "figma"}})

    async def one(self, request):
        key, what = request.match_info["key"], request.match_info["what"]
        assert request.headers.get("X-Figma-Token") == TOKEN
        self.seen.append((what, key))
        nth = len(self.seen)
        self.flying += 1
        self.most = max(self.most, self.flying)
        await asyncio.sleep(0.01)
        self.flying -= 1
        if key in self.closed:
            return web.json_response({"status": 403, "err": "Forbidden"}, status=403)
        if self.fail and nth > self.fail_after:
            status, message, headers = self.fail
            return web.json_response({"status": status, "err": message}, status=status, headers=headers)
        if key not in self.files:
            return web.json_response({"status": 404, "err": "Not found"}, status=404)
        return web.json_response({"status": 200, "meta": {"key": key, "file_key": self.files[key]}})


FILES = {"vmed": LIB, "icon1": LIB, "icon2": OTHER, "stfill": LIB, "sth1": LIB}  # no toast1: 404


def figma_runs(monkeypatch, spec):
    """The CLI's scripts run on the stub, as the plugin would run them."""
    sent = []

    def _exec(code, timeout=60, quick=False, import_timeout=None, **kw):
        sent.append({"code": code, "quick": quick, "import_timeout": import_timeout})
        got = stub_run(code, spec)
        if "error" in got:
            return 200, {"ok": False, "error": got["error"]}
        return 200, {"ok": True, "value": got["r"], "elapsed_ms": 1}

    monkeypatch.setattr(figaro, "_exec", _exec)
    return sent


def scenario(monkeypatch, capsys, body, spec=None, files=None):
    sent = figma_runs(monkeypatch, spec or design())

    async def go():
        async with FakeAssets(monkeypatch, FILES if files is None else files) as figma:
            async with Bridge(monkeypatch, capsys) as b:
                async def libs(*argv):
                    return await asyncio.get_running_loop().run_in_executor(None, b._cli, ["libs", *argv])
                await body(figma, b, libs, sent)
    run(go())


@needs_node
def test_the_report_asks_figma_and_keeps_the_answers(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        code, out, err = await libs()
        assert code == 0, err
        assert sent[0]["quick"] and sent[0]["import_timeout"] == library_report.LIBRARY_WAIT
        assert sorted(figma.seen) == [("components", "icon1"), ("components", "icon2"),
                                      ("components", "toast1"), ("components", "vmed"),
                                      ("styles", "stfill"), ("styles", "sth1")]
        assert 'Libraries used on the page "Page 1"' in out
        assert f"file https://www.figma.com/design/{LIB} (name unknown): 2 components, 2 styles" in out
        assert 'component "Toast" is published no more, or was never in a library REST can see: "Toast" 1:40' in out
        assert '1 variable of collection "Legacy" (old/bg): in no enabled library' in out
        assert "No problems" not in out and "needs a Figma token" not in out
        asked = len(figma.seen)
        code, out, _ = await libs()
        assert code == 0 and len(figma.seen) == asked  # all kept

    scenario(monkeypatch, capsys, body)


@needs_node
def test_published_no_more_is_asked_again_after_a_day_and_a_library_is_not(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        await libs()
        answers = catalog.key_answers()
        for a in answers.values():
            a["at"] -= 2 * 86400
        catalog.keys_path().write_text(json.dumps({"version": 1, "keys": answers}), encoding="utf-8")
        figma.seen.clear()
        figma.files = dict(FILES, toast1=LIB)  # published again
        code, out, _ = await libs()
        assert code == 0 and figma.seen[0] == ("components", "toast1")  # the dead one first
        assert "Toast" not in out.split("Problems:")[1]

    scenario(monkeypatch, capsys, body)


@needs_node
def test_at_most_forty_keys_a_run_and_the_next_run_goes_on(monkeypatch, capsys):
    spec = design()
    spec["pages"][0]["children"] = [node(f"5:{i}", f"i{i}", "INSTANCE", main=f"R:{i}", children=[])
                                    for i in range(45)]
    spec["library"] = [remote_comp(f"R:{i}", f"c{i}", f"k{i:02}") for i in range(45)]

    async def body(figma, b, libs, sent):
        code, out, _ = await libs()
        assert code == 0 and len(figma.seen) == 40
        assert "5 keys not checked, 40 are asked a run" in out and "library unknown: 5 components" in out
        code, out, _ = await libs()
        assert len(figma.seen) == 45 and "not checked" not in out
        assert f"file https://www.figma.com/design/{LIB} (name unknown): 45 components" in out

    scenario(monkeypatch, capsys, body, spec=spec, files={f"k{i:02}": LIB for i in range(45)})


@needs_node
def test_a_catalogue_names_the_library_and_places_its_keys(monkeypatch, capsys):
    catalog.save({"version": 1, "fileKey": LIB, "name": "UI Kit", "read": time.time(), "styles": [],
                  "sets": [{"key": "setbtn", "name": "Button", "variants": [["Size=M", "vmed"]]}],
                  "components": [{"key": "icon1", "name": "i"}]})

    async def body(figma, b, libs, sent):
        _, out, _ = await libs()
        assert ("components", "vmed") not in figma.seen and ("components", "icon1") not in figma.seen
        assert '"UI Kit": 2 components' in out

    scenario(monkeypatch, capsys, body)


@needs_node
def test_without_a_token_it_still_answers_and_says_what_one_would_add(monkeypatch, capsys):
    catalog.save({"version": 1, "fileKey": LIB, "name": "UI Kit", "read": time.time(), "styles": [],
                  "sets": [{"key": "setbtn", "name": "Button", "variants": [["Size=M", "vmed"]]}],
                  "components": []})

    async def body(figma, b, libs, sent):
        bridge_comments.STATE["token"] = None
        code, out, err = await libs()
        assert code == 0 and figma.seen == []
        assert '"UI Kit": 1 component' in out and "library unknown" in out
        assert "needs a Figma token with library_assets:read" in out
        assert "No problems" not in out.split("Problems:")[0]
        assert 'local component "Old header"' in out  # the plugin's share of the report

    scenario(monkeypatch, capsys, body)


@needs_node
@pytest.mark.parametrize("fail,words", [
    ((403, "Invalid scope(s): requires library_assets:read", {}), "lacks the scope library_assets:read"),
    ((401, "Invalid token", {}), "didn't accept the token"),
    ((429, "Rate limit", {"Retry-After": "90"}), "run it again in 90 s"),
    ((500, "Oops", {}), "busy"),
], ids=["scope", "token", "limit", "busy"])
def test_a_refusal_ends_the_asking_and_is_said(monkeypatch, capsys, fail, words):
    async def body(figma, b, libs, sent):
        figma.fail = fail
        code, out, err = await libs()
        assert code == 0 and words in out, out
        assert len(figma.seen) == 1  # the first refusal ends it
        assert catalog.key_answers() == {}
        assert TOKEN not in out + err
        assert bridge_comments.STATE["rejected"] is (fail[0] == 401 and "scope" not in fail[1])

    scenario(monkeypatch, capsys, body)


@needs_node
def test_a_limit_reached_midway_keeps_what_was_answered(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.fail, figma.fail_after = (429, "Rate limit", {}), 2
        code, out, _ = await libs()
        assert code == 0 and "wasn't all asked: Figma's limit" in out
        assert len(catalog.key_answers()) == 2

    scenario(monkeypatch, capsys, body)


@needs_node
def test_an_older_bridge_has_no_keys_route(monkeypatch, capsys):
    figma_runs(monkeypatch, design())
    monkeypatch.setattr(figaro, "_request", lambda *a, **k: (404, {"ok": False, "error": "404: Not Found"}))
    monkeypatch.setattr(sys, "argv", ["figaro", "libs"])
    with pytest.raises(SystemExit) as done:
        figaro.main()
    out = capsys.readouterr().out
    assert done.value.code == 0 and "the bridge runs older code" in out and "start-bridge" in out
    assert "Libraries used" in out and "Problems:" in out


@needs_node
def test_json_and_a_layer_and_nothing_wrong(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        code, out, err = await libs("--json")
        data = json.loads(out)
        assert code == 0 and data["ok"] and data["unchecked"] == 0 and data["notes"] == []
        assert {p["kind"] for p in data["problems"]} == {"deleted", "unpublished", "foreign"}
        assert [p["kind"] for p in data["check"]] == ["hidden"]
        assert data["problems"][0]["says"] and "text" not in data["problems"][0]
        code, out, _ = await libs("1:4")
        assert code == 0 and "No problems: nothing dead or foreign." in out and "Problems:" not in out
        assert '"Tokens" (enabled): 1 variable' in out and 'in "Tokened" 1:4' in out

    scenario(monkeypatch, capsys, body)


@needs_node
def test_a_layer_with_no_library_at_all(monkeypatch, capsys):
    spec = design()
    spec["pages"][0]["children"] = [node("1:9", "Plain", "RECTANGLE")]

    async def body(figma, b, libs, sent):
        code, out, _ = await libs()
        assert code == 0 and 'No library is used on the page "Page 1" (1 layer).' in out
        assert figma.seen == [] and "No problems: nothing dead or foreign." in out

    scenario(monkeypatch, capsys, body, spec=spec)


@needs_node
def test_a_partial_read_is_said_and_does_not_claim_no_problems(monkeypatch, capsys):
    real = library_report.uses_code
    monkeypatch.setattr(library_report, "uses_code", lambda scope, budget: real(scope, budget, max_layers=1))

    async def body(figma, b, libs, sent):
        code, out, err = await libs("file")
        assert code == 0 and "stopped after 1 layer" in err and '"Page 1", "Parts"' in err
        assert "No problems found in what was checked." in out

    scenario(monkeypatch, capsys, body)


def test_the_bridge_checks_the_keys_and_takes_forty(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        for bad in ({"components": "x"}, {"components": ["../me"]}, {"styles": [5]},
                    {"components": ["k"] * 41}):
            r = await b.client.post("/library/keys", json=bad)
            assert r.status == 400, bad
        r = await b.client.post("/library/keys", json={})
        assert (await r.json())["ok"] and figma.seen == []
        bridge_comments.STATE["token"] = None
        r = await b.client.post("/library/keys", json={"components": ["k"]})
        assert r.status == 403 and (await r.json())["needs_token"] and figma.seen == []

    scenario(monkeypatch, capsys, body)


def test_the_new_scope_is_named_where_a_token_is_asked_for():
    assert "library_assets:read" in bridge_library.NEW_TOKEN


def test_libs_takes_a_layer_link_and_publish_none(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(figaro, "_exec", lambda code, *a, **k: sent.append((code, figaro.TARGET)) or (
        0, {"ok": False, "error": "stop here"}))
    link = f"https://www.figma.com/design/{KEY}/F?node-id=1-4"
    monkeypatch.setattr(sys, "argv", ["figaro", "libs", link])
    with pytest.raises(SystemExit):
        figaro.main()
    code, target = sent[0]
    assert '"scope": "1:4"' in code and target == link
    monkeypatch.setattr(sys, "argv", ["figaro", "libs", "--publish", link])
    with pytest.raises(SystemExit) as done:
        figaro.main()
    assert "give no layer" in str(done.value)


# ─── one collection, one library name ─────────────────────────────────────

@needs_node
def test_a_collection_held_under_several_ids_is_one_by_its_key_with_its_present_name():
    spec = design()
    spec["pages"][0]["children"][0]["children"] = [
        node(f"1:{i}", f"r{i}", "RECTANGLE", **bound(f"V:{i}")) for i in (2, 3, 4)]
    spec["variables"] = {f"V:{i}": {"name": name, "key": key, "remote": True, "variableCollectionId": f"C:{i}"}
                         for i, name, key in ((2, "bg", "kbg"), (3, "bg", "kbg"), (4, "fg", "kfg"))}
    spec["collections"] = {f"C:{i}": {"key": "col", "name": "Base colors", "remote": True} for i in (2, 3, 4)}
    spec["enabled"] = []
    got = script(spec)
    [group] = got["collections"]
    assert group["variables"] == ["bg", "fg"] and group["layers"] == 3 and group["name"] == "Base colors"
    spec["enabled"] = [{"key": "col", "name": "Palette", "libraryName": "Kit"}]  # renamed in the library
    got = script(spec)
    assert [g["name"] for g in got["collections"]] == ["Palette"]
    libraries, problems, _ = library_report.build(got, {}, {}, {}, time.time())
    assert not problems and libraries == [{"name": "Kit", "fileKey": None, "components": 0, "styles": 0,
                                           "variables": 2, "collections": ["Palette"], "enabled": True}]


@needs_node
def test_a_library_that_is_not_open_is_named_by_figma_once(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.names = {LIB: "Core UI", OTHER: "Marks"}
        code, out, err = await libs()
        assert code == 0 and '"Core UI": 2 components, 2 styles' in out and '"Marks": 1 component' in out, out
        assert sorted(figma.named) == [LIB, OTHER]
        asked = (len(figma.seen), len(figma.named))
        _, out, _ = await libs()
        assert '"Core UI"' in out and (len(figma.seen), len(figma.named)) == asked  # kept
        names = catalog.file_names()
        for a in names.values():
            a["at"] -= 2 * 86400
        catalog.keep_keys({}, names)
        figma.names[LIB] = "Core UI 2"
        _, out, _ = await libs()
        assert '"Core UI 2"' in out and len(figma.seen) == asked[0]  # the name alone is asked

    scenario(monkeypatch, capsys, body)


@needs_node
def test_without_the_scope_for_names_a_library_shows_its_link(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        code, out, err = await libs()
        assert code == 0 and f"file https://www.figma.com/design/{LIB} (name unknown)" in out
        assert len(figma.named) == 1 and "scope" not in out + err  # one refusal ends the asking
        assert bridge_comments.STATE["rejected"] is False and catalog.file_names() == {}

    scenario(monkeypatch, capsys, body)


def test_a_file_the_account_may_not_read_does_not_end_the_asking_for_names(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.names, figma.meta_fail = {OTHER: "Marks"}, (404, "Not found")
        r = await b.client.post("/library/keys", json={"files": [LIB, OTHER]})
        assert (await r.json())["names"] == {OTHER: "Marks"} and figma.named == [LIB, OTHER]
        r = await b.client.post("/library/keys", json={"files": ["../me"]})
        assert r.status == 400

    scenario(monkeypatch, capsys, body)


@pytest.mark.parametrize("names,name", [({KEY: "UI Kit"}, "UI Kit"), ({}, None)], ids=["named", "no-scope"])
def test_post_library_takes_the_name_from_figma_and_never_fails_for_it(monkeypatch, capsys, names, name):
    async def published(key, token):
        return {"sets": [], "components": [], "styles": []}

    monkeypatch.setattr(bridge_library, "published", published)

    async def body(figma, b, libs, sent):
        figma.names = names
        r = await b.client.post("/library", json={"file": KEY})
        data = await r.json()
        assert r.status == 200 and data["ok"] and data["name"] == name and figma.named == [KEY]

    scenario(monkeypatch, capsys, body)


@needs_node
def test_a_library_the_account_may_not_open_is_said(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.closed = {"vmed", "stfill", "sth1"}
        code, out, _ = await libs()
        assert code == 0 and len(figma.seen) == 6 and figma.most <= 3
        assert "1 component and 2 styles from a library your account can't open (\"Button\", " in out, out
        assert 'component "Toast" is published no more, or was never' in out
        assert '"Button" is published' not in out and "not checked" not in out and "didn't say" not in out
        assert bridge_comments.STATE["rejected"] is False
        asked = len(figma.seen)
        await libs()
        assert len(figma.seen) == asked + 3  # the closed ones alone: asked every run

    scenario(monkeypatch, capsys, body)


@needs_node
def test_a_403_about_the_token_itself_ends_the_asking_and_is_not_kept(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.fail = (403, "Invalid token", {})
        code, out, _ = await libs()
        assert code == 0 and "didn't accept the token" in out and len(figma.seen) == 1
        assert catalog.key_answers() == {} and bridge_comments.STATE["rejected"] is False

    scenario(monkeypatch, capsys, body)


@needs_node
def test_what_is_from_a_library_that_is_not_enabled_is_named(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.names = {LIB: "Tokens", OTHER: "Old marks"}  # "Tokens" is the enabled one
        _, out, _ = await libs()
        first = out.split("by itself:\n")[1].splitlines()[0]
        assert first == ('  "Old marks", not among the enabled libraries with variables: 1 component ("icon/star"): '
                         '"icon swapped" I1:10;swap'), out
        assert '"Tokens", not among' not in out.split("by itself:\n")[1] and "(Figma tells a plugin only which" not in out
        data = json.loads((await libs("--json"))[1])
        assert data["check"][0]["kind"] == "elsewhere" and data["check"][0]["fileKey"] == OTHER
        assert all(p["kind"] not in library_report.CHECK for p in data["problems"])

    scenario(monkeypatch, capsys, body)


@needs_node
def test_a_name_read_off_a_link_is_not_compared(monkeypatch, capsys):
    catalog.save({"version": 1, "fileKey": OTHER, "name": "Tokens kit", "read": time.time(), "styles": [],
                  "sets": [], "components": [{"key": "icon2", "name": "i"}]})

    async def body(figma, b, libs, sent):
        _, out, _ = await libs()
        assert '"Tokens kit": 1 component' in out and "not among the enabled" not in out
        figma.names = {LIB: "Core UI", OTHER: "Tokens"}  # what Figma calls them, once the token may ask
        _, out, _ = await libs()
        checked = out.split("by itself:\n")[1].split("Problems:")[0]
        assert '"Core UI", not among' in checked and '"Tokens", not among' not in checked and '"Tokens kit"' not in out

    scenario(monkeypatch, capsys, body)


@needs_node
def test_two_versions_of_one_style_or_component_are_one_by_key():
    spec = design()
    screen = spec["pages"][0]["children"][0]["children"]
    screen.append(node("1:50", "Again", "RECTANGLE", strokeStyleId="S:primary,2"))
    screen.append(node("1:51", "Toast 2", "INSTANCE", main="R:toast2", children=[]))
    spec["styles"]["S:primary,2"] = dict(spec["styles"]["S:primary"])
    spec["library"].append(remote_comp("R:toast2", "Toast", "toast1"))
    got = script(spec)
    [style] = [s for s in got["styles"] if s["key"] == "stfill"]
    [toast] = [c for c in got["components"] if c["key"] == "toast1"]
    assert layers(style) == ["Old bg", "Again"] and layers(toast) == ["Toast", "Toast 2"]


def test_a_layer_is_named_once_however_many_things_it_uses():
    at = [{"id": "1:1", "name": "a"}]
    p = library_report._several("closed", [("style", "A", [{"at": at, "ids": [0]}]),
                                           ("component", "B", [{"at": at, "ids": [0]}])], " from somewhere")
    assert p["layers"] == at and p["count"] == 1 and p["text"] == '1 component and 1 style from somewhere ("A", "B")'


def no_answer(monkeypatch, times):
    """bridge_comments._call gets no answer the first `times` calls of each path."""
    real, tried = bridge_comments._call, {}

    async def call(method, path, token, body=None, timeout=None):
        tried[path] = tried.get(path, 0) + 1
        if tried[path] <= times:
            raise bridge_comments.FigmaError(0, "network")
        return await real(method, path, token, body, timeout)

    monkeypatch.setattr(bridge_comments, "_call", call)
    monkeypatch.setattr(bridge_library, "RETRY_AFTER", 0)
    return tried


@pytest.mark.parametrize("times,answered", [(1, True), (2, False)], ids=["once", "twice"])
def test_a_lookup_with_no_answer_is_made_once_more(monkeypatch, capsys, times, answered):
    async def body(figma, b, libs, sent):
        figma.names = {LIB: "Core UI"}
        tried = no_answer(monkeypatch, times)
        r = await b.client.post("/library/keys", json={"components": ["vmed"]})
        data = await r.json()
        assert tried["/v1/components/vmed"] == 2
        if answered:
            assert data["components"] == {"vmed": {"file": LIB}} and data["names"] == {LIB: "Core UI"}
            assert data["stopped"] is None and tried[f"/v1/files/{LIB}/meta"] == 2
        else:
            assert data["components"] == {} and data["stopped"]["why"] == "network"

    scenario(monkeypatch, capsys, body)


# ─── what a report must not get wrong ─────────────────────────────────────

def two_libraries(**kw):
    """An icon from a library of icons alone, enabled or not: Figma tells a plugin nothing of it."""
    return dict({"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [
                     node("1:1", "search", "INSTANCE", main="R:i", children=[])]}],
                 "library": [remote_comp("R:i", "icon/search", "icon1")],
                 "enabled": [{"key": "c", "name": "Theme", "libraryName": "Tokens"}]}, **kw)


@needs_node
def test_a_library_not_seen_as_enabled_is_to_check_and_not_a_problem(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.names = {LIB: "Icons"}
        code, out, _ = await libs()
        assert code == 0 and out.index("Libraries used") < out.index("Check them")
        assert ('by itself:\n  "Icons", not among the enabled libraries with variables: 1 component ("icon/search"): "search" 1:1\n'
                "No problems: nothing dead or foreign.\n") in out, out
        assert "Problems:" not in out
        data = json.loads((await libs("--json"))[1])
        assert data["problems"] == [] and data["check"][0]["fileKey"] == LIB

    scenario(monkeypatch, capsys, body, spec=two_libraries())


@needs_node
def test_only_a_name_read_within_a_day_is_compared(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.names = {LIB: "Icons"}
        assert "not among the enabled" in (await libs())[1]
        names = catalog.file_names()
        for a in names.values():
            a["at"] -= 2 * 86400
        catalog.keep_keys({}, names)
        bridge_comments.STATE["token"] = None  # nothing reads the name again
        _, out, _ = await libs()
        assert '"Icons": 1 component' in out and "not among the enabled" not in out

    scenario(monkeypatch, capsys, body, spec=two_libraries())


@needs_node
def test_a_layer_that_uses_two_things_counts_once():
    rows = [node(f"1:{i}", f"t{i}", "TEXT", textStyleId="S:t", fillStyleId="S:c") for i in range(10)]
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": rows}],
            "styles": {"S:t": {"key": "a", "name": "Body", "remote": True, "type": "TEXT"},
                       "S:c": {"key": "b", "name": "Ink", "remote": True, "type": "PAINT"}},
            "enabled": [{"key": "c", "name": "Theme", "libraryName": "Tokens"}]}
    now = time.time()
    _, [line], _ = library_report.build(script(spec), {f"styles:{k}": {"file": LIB, "at": now} for k in "ab"},
                                        {}, {LIB: "Type"}, now)
    assert line["count"] == 10 and library_report._problem_line(line).endswith('"t2" 1:2 +7 layers more')


@needs_node
def test_a_library_opened_to_a_new_token_is_asked_about_again(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        figma.closed = {"vmed", "stfill", "sth1"}
        assert "can't open" in (await libs())[1]
        assert catalog.key_answers()["styles:stfill"]["closed"] is True
        figma.closed = set()
        _, out, _ = await libs()
        assert "can't open" not in out and catalog.key_answers()["styles:stfill"]["file"] == LIB

    scenario(monkeypatch, capsys, body)


def test_keys_of_closed_files_are_asked_after_all_the_others():
    now = time.time()
    groups = library_report._groups([a_comp("shut", 9), a_comp("unknown", 1), a_comp("old", 2), a_comp("opened", 1)])
    answers = {"components:shut": {"closed": True, "at": now}, "components:old": {"file": LIB, "at": now - 3 * 86400},
               "components:opened": {"closed": True, "at": now - 3 * 86400}}
    assert library_report.plan(groups, [], answers, {}, now) == [
        ("components", "unknown"), ("components", "old"), ("components", "shut"), ("components", "opened")]


@needs_node
def test_more_closed_keys_than_a_run_asks_do_not_keep_the_others_waiting(monkeypatch, capsys):
    rows = [node(f"5:{i}:{n}", f"i{i}", "INSTANCE", main=f"R:{i}", children=[]) for i in range(45) for n in (0, 1)]
    spec = design()
    spec["pages"][0]["children"] = rows + [node("6:1", "dead", "INSTANCE", main="R:dead", children=[])]
    spec["library"] = [remote_comp(f"R:{i}", f"c{i}", f"k{i:02}") for i in range(45)]
    spec["library"].append(remote_comp("R:dead", "Gone one", "dead"))

    async def body(figma, b, libs, sent):
        figma.closed = {f"k{i:02}" for i in range(45)}
        _, out, _ = await libs()
        assert len(figma.seen) == 40 and "6 keys not checked, 40 are asked a run" in out
        figma.fail = (400, "Bad request", {})  # no answer for a key that isn't closed
        _, out, _ = await libs()
        assert len(figma.seen) == 80 and "didn't say whether 1 key is published" in out, out
        assert "are asked a run" not in out  # what is left over the 40 is closed
        figma.fail = None
        _, out, _ = await libs()
        assert len(figma.seen) == 120 and ("components", "dead") in figma.seen
        assert '"Gone one" is published no more' in out
        assert "45 components from a library your account can't open" in out, out  # asked or not
        assert "not checked" not in out and "didn't say" not in out

    scenario(monkeypatch, capsys, body, spec=spec)


@needs_node
def test_a_library_s_copy_says_it_is_hidden_so_only_its_name_counts():
    _, lines, _ = built(design())
    assert [p["kind"] for p in lines if p.get("name") == "Legacy"] == ["foreign"]


@needs_node
def test_what_is_named_as_hidden_is_one_line_a_kind_to_check(monkeypatch, capsys):
    names = [".wrapper", ".title", ".radio", ".prefix"]
    spec = two_libraries()
    spec["pages"][0]["children"] = [
        node(f"5:{i}:{n}", f"part {i}", "INSTANCE", main=f"R:{i}", children=[]) for i in range(4) for n in (0, 1)]
    spec["pages"][0]["children"] += [node(f"6:{i}", f"v{i}", "RECTANGLE", **bound(f"V:{i}")) for i in range(2)]
    spec["library"] = [remote_comp(f"R:{i}", name, f"h{i}") for i, name in enumerate(names)]
    spec["variables"] = {f"V:{i}": {"name": f"n{i}", "remote": True, "variableCollectionId": f"C:{i}"}
                         for i in range(2)}
    spec["collections"] = {f"C:{i}": {"key": f"col{i}", "name": name, "remote": True}
                           for i, name in enumerate(["_base", ".meta"])}

    async def body(figma, b, libs, sent):
        _, out, _ = await libs()
        lines = out.split("Check them, none is a problem by itself:\n")[1].splitlines()
        assert lines[0] == ('  not published, maybe hidden parts of a library: 4 components on 8 layers '
                            '(".wrapper", ".title", ".radio" +1): "part 0" 5:0:0, "part 0" 5:0:1, "part 1" 5:1:0 '
                            "+5 layers more"), out
        assert lines[1] == ('  maybe hidden collections of an enabled library: 2 collections with 2 variables on '
                            '2 layers ("_base", ".meta"): "v0" 6:0, "v1" 6:1'), out
        assert lines[2] == "No problems: nothing dead or foreign." and "Problems:" not in out

    scenario(monkeypatch, capsys, body, spec=spec, files={})


@needs_node
def test_what_a_library_style_binds_is_the_library_s():
    def rect(id, style):
        return node(id, style, "RECTANGLE", fillStyleId=style, **bound("V:p"))

    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [
                rect("1:1", "S:remote"),
                node("1:2", "text", "TEXT", textStyleId="S:type", boundVariables={"fontSize": [var("V:size")]}),
                node("1:3", "mixed", "TEXT", fills="MIXED", fillStyleId="MIXED", textStyleId="",
                     segments=[{"textStyleId": "", "fillStyleId": "S:remote", "fills": [fill("V:p")],
                                "boundVariables": {}}])]}],
            "styles": {"S:remote": {"key": "r", "name": "Brand", "remote": True, "type": "PAINT"},
                       "S:type": {"key": "t", "name": "Body", "remote": True, "type": "TEXT"},
                       "S:mine": {"key": "m", "name": "Mine", "remote": False, "type": "PAINT"}},
            "variables": {v: {"name": v, "remote": True, "variableCollectionId": "C:p"} for v in ("V:p", "V:size")},
            "collections": {"C:p": {"key": "prim", "name": "Primitives", "remote": True}}, "enabled": []}
    spec["pages"][0]["children"].append(
        node("1:5", "effects", "FRAME", effectStyleId="S:shadow", gridStyleId="S:grid",
             effects=[{"type": "DROP_SHADOW", "boundVariables": {"color": var("V:p")}}],
             layoutGrids=[{"boundVariables": {"gutterSize": var("V:size")}}]))
    for style in ("shadow", "grid"):
        spec["styles"][f"S:{style}"] = {"key": style, "name": style, "remote": True, "type": style.upper()}
    assert script(spec)["collections"] == []
    spec["pages"][0]["children"].append(rect("1:4", "S:mine"))  # the file's own style: its variables are too
    [group] = script(spec)["collections"]
    assert layers(group) == ["S:mine"]


@needs_node
def test_a_layer_with_mixed_fills_and_no_segments_keeps_its_variables():
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [
                node("1:1", "regions", "VECTOR", fills="MIXED", fillStyleId="MIXED",
                     boundVariables={"fills": [var("V:p")]})]}],
            "variables": {"V:p": {"name": "p", "remote": True, "variableCollectionId": "C:p"}},
            "collections": {"C:p": {"key": "prim", "name": "Primitives", "remote": True}}, "enabled": []}
    [group] = script(spec)["collections"]
    assert layers(group) == ["regions"]


@needs_node
def test_a_save_does_not_sweep_a_catalogue_the_report_leans_on(monkeypatch, capsys):
    third = "L3cccccccccccccccccccc"
    long_ago = time.time() - 95 * 86400
    for file_key, key, read in ((LIB, "icon1", time.time()), (OTHER, "another", long_ago),
                                (third, "unused", long_ago)):
        catalog.save({"version": 1, "fileKey": file_key, "name": "Kit", "read": read, "styles": [],
                      "sets": [], "components": [{"key": key, "name": "i"}]})
    for file_key in (LIB, OTHER, third):
        os.utime(catalog.path_of(file_key), (long_ago, long_ago))
    spec = two_libraries()
    spec["pages"][0]["children"].append(node("1:2", "toast", "INSTANCE", main="R:t", children=[]))
    spec["library"].append(remote_comp("R:t", "Toast", "toast1"))

    async def body(figma, b, libs, sent):
        await libs()  # LIB's catalogue places the icon; only Figma says the toast is from OTHER
        assert catalog.path_of(LIB).exists() and catalog.path_of(OTHER).exists()
        assert not catalog.path_of(third).exists()  # the save did sweep

    scenario(monkeypatch, capsys, body, spec=spec, files={"icon1": LIB, "toast1": OTHER})


@needs_node
def test_a_catalogue_the_report_leans_on_counts_as_used(monkeypatch, capsys):
    for file_key, key in ((LIB, "icon1"), (OTHER, "nothing-here")):
        catalog.save({"version": 1, "fileKey": file_key, "name": "Kit", "read": time.time(), "styles": [],
                      "sets": [], "components": [{"key": key, "name": "i"}]})
    long_ago = time.time() - 80 * 86400
    for file_key in (LIB, OTHER):
        os.utime(catalog.path_of(file_key), (long_ago, long_ago))

    async def body(figma, b, libs, sent):
        await libs()
        assert catalog.path_of(LIB).stat().st_mtime > long_ago + 86400
        assert abs(catalog.path_of(OTHER).stat().st_mtime - long_ago) < 2

    scenario(monkeypatch, capsys, body, spec=two_libraries())


@needs_node
def test_without_an_answer_the_verdict_is_only_about_what_was_checked(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        bridge_comments.STATE["token"] = None
        _, out, _ = await libs()
        assert "No problems found in what was checked." in out and "nothing dead or foreign" not in out

    scenario(monkeypatch, capsys, body, spec=two_libraries())


@needs_node
def test_pages_that_take_too_long_still_leave_time_to_ask():
    spec = library_file()
    spec["pages"][1]["slow"] = 600
    spec["pages"].append({"id": "0:3", "name": "Far", "type": "PAGE", "children": []})
    # half of 1,000 ms is gone after the first page; 500 ms are gone before it ends
    for budget in (1000, 500):
        answer = publish(spec, budget, at_once=2, limit=4000)["r"]
        assert answer["pagesLeft"] == ["Far"] and answer["unread"] == 0 and answer["items"], (budget, answer)
    assert library_report._publish_partial(answer) == [
        'stopped at the time limit (pages not read: "Far"): run it again with a longer --timeout']


def many_components(n, **kw):
    return dict({"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [
        node(f"1:{i}", f"c{i}", "COMPONENT", remote=False) for i in range(n)]}]}, **kw)


@needs_node
def test_a_page_that_takes_most_of_the_time_does_not_lose_the_report():
    spec = many_components(200, deadline=3000, statusDelay=100)
    spec["pages"][0]["slow"] = 2600
    answer = publish(spec, 2100, limit=3000)["r"]
    assert answer["stopped"] and answer["unread"] == 200, answer


@needs_node
def test_a_status_that_hangs_does_not_outlast_the_script():
    spec = many_components(3, deadline=2000)
    for n in spec["pages"][0]["children"]:
        n["status"] = "HANG"
    answer = publish(spec, 1400, limit=2000)["r"]
    assert answer["failed"] == 3, answer


def test_what_was_found_and_not_asked_about_is_said():
    lines = library_report._publish_partial({"stopped": True, "unread": 12, "pagesLeft": []})
    assert lines == ["stopped at the time limit (12 found but not asked about): run it again with a longer "
                     "--timeout"]


# ─── --publish ────────────────────────────────────────────────────────────

def made(name, status="CURRENT", **kw):
    return dict({"name": name, "status": status}, **kw)


def library_file():
    def comp(id, name, status, type="COMPONENT", **kw):
        return node(id, name, type, status=status, remote=False, **kw)

    return {
        "pages": [
            {"id": "0:1", "name": "Page 1", "type": "PAGE", "children": [
                comp("1:1", "Toast", "UNPUBLISHED"),
                comp("1:2", "Button", "CHANGED", "COMPONENT_SET", children=[
                    comp("1:3", "Size=L", "UNPUBLISHED"), comp("1:4", "Size=M", "CURRENT")]),
                comp("1:5", "Card", "CURRENT"),
                comp("1:6", "_Base", "UNPUBLISHED"),
                node("1:7", "Remote thing", "COMPONENT", status="UNPUBLISHED", remote=True),
            ]},
            {"id": "0:2", "name": "More", "type": "PAGE", "unloaded": True, "children": [
                comp("2:1", ".draft", "UNPUBLISHED"), comp("2:2", "Avatar", "CHANGED")]},
        ],
        "local": {
            "paint": [made("Primary/500", "CHANGED"), made("Gray", "CURRENT"), made("_secret", "UNPUBLISHED")],
            "text": [made("Heading", "UNPUBLISHED")],
            "collections": [made("Tokens", "CHANGED", id="c1"), made("_internal", "UNPUBLISHED", id="c2"),
                            made("Hidden", "UNPUBLISHED", id="c3", hiddenFromPublishing=True)],
            "variables": [made("color/accent", "UNPUBLISHED", variableCollectionId="c1"),
                          made("color/old", "CURRENT", variableCollectionId="c1"),
                          made("_tmp", "UNPUBLISHED", variableCollectionId="c1"),
                          made("x", "UNPUBLISHED", variableCollectionId="c2"),
                          made("y", "UNPUBLISHED", variableCollectionId="c1", hiddenFromPublishing=True)],
        },
    }


@needs_node
def test_publish_lists_the_new_and_the_changed_and_counts_the_hidden():
    got = publish(library_file())
    answer = got["r"]
    assert [(i["kind"], i["name"], i["status"]) for i in answer["items"]] == [
        ("component", "Toast", "UNPUBLISHED"), ("component", "Button", "CHANGED"),
        ("component", "Avatar", "CHANGED"), ("style", "Primary/500", "CHANGED"),
        ("style", "Heading", "UNPUBLISHED"), ("collection", "Tokens", "CHANGED"),
        ("variable", "color/accent", "UNPUBLISHED")]
    assert answer["total"] == {"component": 4, "style": 3, "variable": 2, "collection": 1}
    assert (answer["current"], answer["failed"], answer["stopped"]) == (3, 0, False)
    assert answer["hidden"] == 8  # _Base, .draft, _secret, _internal, Hidden, _tmp, x, y
    assert "Size=L" not in got["asked"] and "Remote thing" not in got["asked"]
    assert got["skip"] is False  # as the script found it

    lines = library_report.publish_text(dict(answer, fileKey=KEY))
    assert lines[0] == 'To publish from "Draft": 3 new, 4 changed (3 published and unchanged; 8 hidden left out)'
    assert lines[1] == "Components:"
    assert lines[2].startswith(f'  changed "Avatar"  https://www.figma.com/design/{KEY}/')
    assert lines[3].startswith('  changed "Button"  https://')
    assert lines[4] == '  new on page "Page 1" (1):'
    assert lines[5].startswith('    new     "Toast"  https://') and lines[5].endswith("?node-id=1-1")
    assert "Variable collections:" in lines
    assert '  new     "color/accent" (Tokens)' in lines


@needs_node
def test_a_file_never_published_is_one_line():
    spec = library_file()
    for page in spec["pages"]:
        for n in page["children"]:
            n["status"] = "UNPUBLISHED"
    for kind in spec["local"].values():
        for n in kind:
            n["status"] = "UNPUBLISHED"
    answer = publish(spec)["r"]
    assert library_report.publish_text(answer) == [
        '"Draft" was never published: 4 components, 3 styles, 2 variables, 1 variable collection; '
        "8 hidden left out"]


@needs_node
def test_all_current_and_nothing_of_its_own():
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [
        node("1:1", "Card", "COMPONENT", status="CURRENT", remote=False)]}]}
    deleted = "(deleted ones aren't visible to a plugin: Figma's Publish dialog shows them)"
    assert library_report.publish_text(publish(spec)["r"]) == [
        'Nothing new or changed to publish in "Draft" (1 component)', deleted]
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [node("1:1", "F")]}]}
    assert library_report.publish_text(publish(spec)["r"]) == [
        '"Draft": it has no components, styles or variables to publish', deleted]
    spec["local"] = {"paint": [made("_hidden")]}
    assert library_report.publish_text(publish(spec)["r"]) == [
        '"Draft": it has no components, styles or variables to publish; 1 hidden left out', deleted]


@needs_node
def test_a_status_that_never_answers_is_left_and_said():
    spec = library_file()
    for n in spec["pages"][0]["children"]:
        n["status"] = "HANG"
    started = time.monotonic()
    got = publish(spec, status_wait=50, at_once=2)
    answer = got["r"]
    assert time.monotonic() - started < 20
    assert answer["failed"] >= 3 and len(got["asked"]) == 2  # a whole silent batch: no more are asked
    assert library_report._publish_partial(answer) == [
        f"Figma didn't give the status of {answer['failed']}: run it again"]
    assert not library_report.publish_text(answer)[0].endswith("was never published")


@needs_node
def test_statuses_are_asked_together_and_only_of_sets():
    got = publish(library_file(), at_once=4)
    assert got["most"] == 4 and "Size=L" not in got["asked"]
    assert publish(library_file(), at_once=1)["r"] == got["r"]  # in the same order


@needs_node
def test_new_components_are_grouped_by_page_and_a_cut_list_still_counts_them():
    def page(n, name, many):
        return {"id": f"0:{n}", "name": name, "type": "PAGE", "children": [
            node(f"{n}:{i}", f"{name} {i:02}", "COMPONENT", status="UNPUBLISHED", remote=False) for i in range(many)]}

    kit = page(1, "Kit", 2)
    kit["children"].append(node("1:9", "Done", "COMPONENT", status="CHANGED", remote=False))
    answer = publish({"pages": [kit, page(2, "Sandbox", 40), page(3, "Drafts", 3)]})["r"]
    lines = library_report.publish_text(dict(answer, fileKey=KEY))
    assert lines[2].startswith('  changed "Done"') and lines[3] == '  new on page "Kit" (2):'
    assert lines[6] == '  new on page "Sandbox" (40):'
    assert len(lines) == 2 + 30 + 1
    assert lines[-1] == '  … 19 more (--all); new by page: "Kit" 2, "Sandbox" 40, "Drafts" 3'
    assert '  new on page "Drafts" (3):' in library_report.publish_text(answer, every=True)


@needs_node
def test_publish_out_of_time_says_what_was_not_read():
    answer = publish(library_file(), budget=-1)["r"]
    assert answer["stopped"] and answer["pagesLeft"] == ["Page 1", "More"]
    assert "pages not read" in library_report._publish_partial(answer)[0]
    assert library_report.publish_text(answer)[0] == '"Draft": nothing was read'


@needs_node
def test_the_command_publish(monkeypatch, capsys):
    async def body(figma, b, libs, sent):
        code, out, err = await libs("--publish")
        assert code == 0 and out.startswith('To publish from "Draft": 3 new, 4 changed')
        assert figma.seen == [] and sent[0]["quick"]
        code, out, _ = await libs("--publish", "--json")
        data = json.loads(out)
        assert data["ok"] and data["total"]["component"] == 4 and data["notes"] == []
        toast = data["items"][0]
        assert toast["name"] == "Toast" and toast["url"].endswith("?node-id=1-1") and "url" not in data["items"][-1]

    scenario(monkeypatch, capsys, body, spec=library_file())
