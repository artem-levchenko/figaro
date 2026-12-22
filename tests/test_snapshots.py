"""`figaro snap`, `figaro diff` and the snapshots `figaro done` keeps (snapshots.py).

The script that reads the layers runs by node on a stub of Figma, with instances and mixed
text; the comparison is plain functions over two of its trees; the commands run through
figaro.main with a stand-in for the bridge.

    pytest tests/test_snapshots.py
"""
import copy
import json
import os
import shutil
import subprocess
import time

import pytest

import snapshots
from test_bridge import make_client, run
from test_cli import FakeBridge, cli, no_autostart  # noqa: F401  (the fixture)
from test_exec import CAPS as OLD_CAPS, FakePlugin

KEY = "K" * 22  # a made-up key in the form of Figma's
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

# ─── the script, on a stub of Figma ──────────────────────────────────────

STUB = r"""
// through stdin: Windows cuts a command line at 32767 characters
const [code, spec] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const MIXED = Symbol("mixed");
const byId = {}, all = {};  // `all`: what only getMainComponentAsync gives, too
let checks = 0;
const build = (s, parent) => {
  const n = Object.assign({}, s);
  n.parent = parent;
  byId[n.id] = all[n.id] = n;
  for (const k of Object.keys(n)) if (n[k] === "MIXED") n[k] = MIXED;
  if (s.children) n.children = s.children.map((c) => build(c, n));
  if ((spec.broken || []).includes(n.id)) {
    Object.defineProperty(n, "opacity", { get: () => { throw new Error("boom"); } });
  }
  if ((spec.unloaded || []).includes(n.id)) {  // a page Figma has not loaded yet
    const kids = n.children;
    let loaded = false;
    Object.defineProperty(n, "children", { get: () => {
      if (!loaded) throw new Error("the page is not loaded");
      return kids;
    } });
    n.loadAsync = async () => { loaded = true; };
  }
  if (n.type === "TEXT") n.getStyledTextSegments = () => n.segments || [];
  if (n.type === "INSTANCE") n.getMainComponentAsync = async () => (n.main ? all[n.main] : null);
  n.findAllWithCriteria = (q) => {
    const out = [];
    const go = (m) => {
      for (const c of m.children || []) {
        if (figma.skipInvisibleInstanceChildren && c.visible === false) continue;
        if (q.types.includes(c.type)) out.push(c);
        go(c);
      }
    };
    go(n);
    return out;
  };
  const name = n.name;
  Object.defineProperty(n, "name", { enumerable: true, get() {
    if (unseen(n)) {
      throw new Error('in get_name: The node (instance sublayer or table cell) with id "' + n.id +
        '" does not exist');
    }
    return name;
  } });
  return n;
};
// With the flag on, Figma can't read a hidden layer inside an instance, nor what it holds.
const unseen = (n) => {
  if (!figma.skipInvisibleInstanceChildren) return false;
  let hidden = false;
  for (let p = n; p; p = p.parent) {
    if (p !== n && p.type === "INSTANCE" && hidden) return true;
    if (p.visible === false) hidden = true;
  }
  return false;
};
const root = { id: "0:0", name: "Draft", type: "DOCUMENT", parent: null };
const pages = spec.pages.map((p) => build(p, root));
root.children = pages;
for (const s of spec.library || []) build(s, null);
for (const id of spec.hideFromSync || []) delete byId[id];
const figma = {
  skipInvisibleInstanceChildren: !!spec.skip,
  mixed: MIXED, fileKey: spec.fileKey === undefined ? "KEY" : spec.fileKey, root,
  getNodeById: (id) => (byId[id] && !unseen(byId[id]) ? byId[id] : null),
  variables: { getVariableByIdAsync: async (id) => (spec.vars && spec.vars[id] ? { name: spec.vars[id] } : null) },
  getStyleByIdAsync: async (id) => (spec.styles && spec.styles[id] ? { name: spec.styles[id] } : null),
};
pages[0].selection = (spec.selection || []).map((i) => byId[i]);
// reading only: the script must never switch the designer's page
Object.defineProperty(figma, "currentPage", { get: () => pages[0] });
const h = {
  ck: () => { if (++checks > (spec.deadline || Infinity)) throw new Error("aborted: past the deadline"); },
  resolve: async (id) => {
    if (id === "page") return figma.currentPage;
    if (!byId[id]) throw new Error("no node " + id);
    return byId[id];
  },
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction("figma", "h", '"use strict";\n' + code)(figma, h)
  .then((r) => ({ r, checks }), (e) => ({ error: String(e.message) }))
  .then((got) => console.log(JSON.stringify(Object.assign(got, { skip: figma.skipInvisibleInstanceChildren }))));
"""


def stub_run(code, spec):
    """The script on the stub: {r: its value, checks} or {error}, and the flag it left, skip."""
    out = subprocess.run(["node", "-e", STUB], input=json.dumps([code, spec]), capture_output=True,
                         text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def run_script(code, spec):
    got = stub_run(code, spec)
    assert "r" in got, got
    return got["r"], got["checks"]


def paint(color, var=None, **kw):
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    p = dict({"type": "SOLID", "color": {"r": r, "g": g, "b": b}}, **kw)
    if var:
        p["boundVariables"] = {"color": {"id": var}}
    return p


def seg(chars, size=14, style="Regular", fill="#111111", **kw):
    return dict({"characters": chars, "fontName": {"family": "Inter", "style": style}, "fontSize": size,
                 "lineHeight": {"unit": "AUTO"}, "letterSpacing": {"unit": "PERCENT", "value": 0},
                 "textCase": "ORIGINAL", "textDecoration": "NONE", "fills": [paint(fill)],
                 "textStyleId": "", "fillStyleId": ""}, **kw)


def layer(id, name, type="FRAME", x=0, y=0, w=100, h=40, **kw):
    return dict({"id": id, "name": name, "type": type, "x": x, "y": y, "width": w, "height": h,
                 "visible": True, "opacity": 1, "blendMode": "PASS_THROUGH", "rotation": 0,
                 "fills": [], "strokes": [], "effects": []}, **kw)


def design(padding=12, fill="#999999", fill_var="V:gray", label="Buy", size="M", badge=14,
           nested_fill="#ffffff", price_size=14, order=("1:20", "1:30")):
    """A page: a card with an auto-layout button (a text, mixed) and an instance of a chip."""
    button = layer("1:20", "Button", x=16, y=16, w=120, h=40, layoutMode="HORIZONTAL", layoutWrap="NO_WRAP",
                   paddingTop=padding, paddingRight=padding, paddingBottom=padding, paddingLeft=padding,
                   itemSpacing=8, primaryAxisAlignItems="MIN", counterAxisAlignItems="CENTER",
                   layoutSizingHorizontal="HUG", layoutSizingVertical="FIXED",
                   fills=[paint(fill, fill_var)], cornerRadius=8, clipsContent=False,
                   children=[layer("1:21", "Label", "TEXT", x=12, y=10, w=40, h=20, characters=label + " now",
                                   textAlignHorizontal="LEFT", textAlignVertical="TOP",
                                   textAutoResize="WIDTH_AND_HEIGHT",
                                   segments=[seg(label, price_size), seg(" now", 14, "Bold", "#ff0000")])])
    chip = layer("1:30", "Chip", "INSTANCE", x=16, y=70, w=80, h=24, main="5:2",
                 componentProperties={
                     "Size": {"type": "VARIANT", "value": size},
                     "Text#5:0": {"type": "TEXT", "value": "New"},
                     "Icon#5:1": {"type": "INSTANCE_SWAP", "value": "6:1"}},
                 overrides=[{"id": "1:30", "overriddenFields": ["name"]},
                            {"id": "I1:30;5:3", "overriddenFields": ["fontSize", "fills"]},
                            {"id": "I1:30;9:9", "overriddenFields": ["fills"]}],
                 children=[layer("I1:30;5:3", "Badge", "TEXT", characters="New", textAlignHorizontal="LEFT",
                                 textAlignVertical="TOP", textAutoResize="NONE",
                                 segments=[seg("New", badge, fill=nested_fill)])])
    kids = {"1:20": button, "1:30": chip}
    card = layer("1:10", "Card", x=0, y=0, w=320, h=200, children=[kids[i] for i in order],
                 minWidth=None, maxWidth=None, minHeight=None, maxHeight=None,
                 constraints={"horizontal": "MIN", "vertical": "MIN"})
    component = {"id": "5:0", "name": "Chip", "type": "COMPONENT_SET", "children": [
        layer("5:2", "Size=M", "COMPONENT", children=[
            layer("5:3", "Badge", "TEXT", characters="New", textAlignHorizontal="LEFT", textAlignVertical="TOP",
                  textAutoResize="NONE", segments=[seg("New", 14, fill="#ffffff")])])]}
    section = {"id": "1:5", "name": "Flows", "type": "SECTION", "children": [card]}
    return {"pages": [{"id": "0:1", "name": "Page 1", "type": "PAGE", "children": [section]}],
            "library": [component, layer("6:1", "star", "COMPONENT")],
            "vars": {"V:gray": "Gray/500", "V:blue": "Blue/600"}}


def read(spec, *ids, **kw):
    value, checks = run_script(snapshots.read_code(ids or ["1:10"], **kw), spec)
    return value, checks


@needs_node
def test_the_script_reads_a_frame_with_an_instance_and_mixed_text():
    value, checks = read(design())
    assert value["fileKey"] == "KEY" and value["file"] == "Draft"
    [got] = value["results"]
    assert (got["id"], got["top"], got["parent"]["type"]) == ("1:10", True, "SECTION")
    assert got["page"] == {"id": "0:1", "name": "Page 1"}
    assert value["pageTops"] == {"0:1": ["1:5", "1:10"]}
    card = got["tree"]
    button, chip = card["kids"]
    assert button["al"] == {"mode": "HORIZONTAL", "pad": [12, 12, 12, 12], "wrap": False, "gap": 8,
                            "main": "MIN", "cross": "CENTER"}
    assert button["fills"] == [{"type": "SOLID", "color": "#999999", "var": {"id": "V:gray", "name": "Gray/500"}}]
    assert button["radius"] == [8, 8, 8, 8]
    text = button["kids"][0]["text"]
    assert [s["n"] for s in text["segs"]] == [3, 4]
    assert text["segs"][1]["font"] == "Inter Bold" and text["segs"][1]["fills"][0]["color"] == "#ff0000"
    assert button["kids"][0]["flow"] is True and "fills" not in button["kids"][0]
    inst = chip["inst"]
    assert inst["main"] == {"id": "5:2", "name": "Size=M"} and inst["set"] == {"id": "5:0", "name": "Chip"}
    assert inst["props"]["Icon#5:1"] == {"v": "star", "id": "6:1"}
    # the instance's own override is left to its own fields; an id Figma no longer has is left out
    assert list(inst["over"]) == ["I1:30;5:3"]
    badge = inst["over"]["I1:30;5:3"]
    assert badge["path"] == ["Badge"] and badge["base"]["id"] == "5:3"
    assert "kids" not in chip  # an instance is not walked
    assert checks >= 3 + 1


@needs_node
def test_two_readings_of_the_script_give_the_changes_in_words():
    before = read(design())[0]["results"][0]["tree"]
    after = read(design(padding=16, fill="#0055ff", fill_var="V:blue", label="Pay", size="L",
                        nested_fill="#000000", badge=16))[0]["results"][0]["tree"]
    lines = [snapshots.entry_line(e) for e in snapshots.compare(before, after)]
    assert lines == [
        'Card > Button (1:20): fill Gray/500 → Blue/600, padding 12 → 16',
        'Card > Button > Label (1:21): text "Buy now" → "Pay now"',
        'Card > Chip (1:30): Size "M" → "L"',
        'Card > Chip > Badge (I1:30;5:3): size 14 → 16, fill #ffffff → #000000',
    ]
    same = read(design())[0]["results"][0]["tree"]
    assert snapshots.compare(before, same) == []


@needs_node
def test_a_changed_part_of_a_mixed_text_names_its_characters():
    before = read(design())[0]["results"][0]["tree"]
    after = read(design(price_size=20))[0]["results"][0]["tree"]
    [entry] = snapshots.compare(before, after)
    assert [c["text"] for c in entry["changes"]] == ['size 14 → 20 on "Buy"']


def tinted(overridden, opacity=0.12):
    """The design with a dot in the chip. `overridden`: the chip's text and the dot's fill are
    changed in this instance, and listed in the form Figma gives: the layers' own ids, a text
    with both "characters" and "styledTextSegments"."""
    spec = design()
    card = spec["pages"][0]["children"][0]["children"][0]
    chip = next(c for c in card["children"] if c["id"] == "1:30")
    text, dot = "New", paint("#ffffff")
    chip["overrides"] = []
    if overridden:
        # a colour and its opacity as one variable: Figma reads both, with one bound variable
        text, dot = "Sale", paint("#000000", "V:tint", opacity=opacity)
        chip["overrides"] = [{"id": "I1:30;5:4", "overriddenFields": ["fills"]},
                             {"id": "I1:30;5:3", "overriddenFields": ["characters", "styledTextSegments"]}]
    chip["children"][0].update(characters=text, segments=[seg(text, fill="#ffffff")])
    chip["children"].append(layer("I1:30;5:4", "Dot", "RECTANGLE", fills=[dot]))
    spec["library"][0]["children"][0]["children"].append(
        layer("5:4", "Dot", "RECTANGLE", fills=[paint("#ffffff")]))
    spec["vars"]["V:tint"] = "Ink/12"
    return spec


@needs_node
def test_overrides_as_figma_lists_them_and_a_colour_with_its_opacity_in_one_variable():
    def lines(a, b):
        trees = [read(spec)[0]["results"][0]["tree"] for spec in (a, b)]
        return [snapshots.entry_line(e) for e in snapshots.compare(*trees)]

    assert lines(tinted(False), tinted(True)) == [
        "Card > Chip > Dot (I1:30;5:4): fill #ffffff → Ink/12",
        'Card > Chip > Badge (I1:30;5:3): text "New" → "Sale"',
    ]
    assert lines(tinted(True), tinted(True, opacity=0.2)) == [
        "Card > Chip > Dot (I1:30;5:4): fill Ink/12: value #000000 12% → #000000 20%"]


def swapped(size, **own_changes):
    """A page with one instance of a button that has two sizes, each with its own padding,
    height, fill and label size. `own_changes`: what this instance has on top."""
    def look(v):
        big = v == "L"
        return dict(layoutMode="HORIZONTAL", layoutWrap="NO_WRAP", paddingTop=0, paddingBottom=0,
                    paddingLeft=16 if big else 8, paddingRight=16 if big else 8, itemSpacing=4,
                    primaryAxisAlignItems="MIN", counterAxisAlignItems="CENTER", w=120 if big else 80,
                    h=48 if big else 32, fills=[paint("#0000ff" if big else "#ff0000")])

    def label(v, id, chars="Buy"):
        return layer(id, "Label", "TEXT", characters=chars, textAlignHorizontal="LEFT", textAlignVertical="TOP",
                     textAutoResize="NONE", segments=[seg(chars, 16 if v == "L" else 14)])

    main = {"M": "5:1", "L": "5:2"}[size]
    mine = dict(look(size), **own_changes)
    text = mine.pop("text", None)
    w, h_ = mine.pop("w"), mine.pop("h")
    sub = f"I1:30;{main}0"
    button = layer("1:30", "Button", "INSTANCE", w=w, h=h_, main=main,
                   componentProperties={"Size": {"type": "VARIANT", "value": size}},
                   overrides=[{"id": sub, "overriddenFields": ["characters", "fontSize"]}] if text else [],
                   children=[label(size, sub, text or "Buy")], **mine)
    variants = []
    for v, vid in (("M", "5:1"), ("L", "5:2")):
        own = look(v)
        variants.append(layer(vid, f"Size={v}", "COMPONENT", w=own.pop("w"), h=own.pop("h"),
                              children=[label(v, vid + "0")], **own))
    return {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [button]}],
            "library": [{"id": "5:0", "name": "Button", "type": "COMPONENT_SET", "children": variants}]}


def swap_lines(before, after):
    trees = [read(before, "1:30")[0]["results"][0]["tree"],
             read(after, "1:30", own=True)[0]["results"][0]["tree"]]
    return [snapshots.entry_line(e) for e in snapshots.compare(*trees)]


@needs_node
def test_what_a_variant_switch_brings_by_itself_is_no_change():
    assert swap_lines(swapped("M"), swapped("L")) == ['Button (1:30): Size "M" → "L"']
    # a real override on top of the new variant still shows
    assert swap_lines(swapped("M"), swapped("L", paddingLeft=24, fills=[paint("#00ff00")])) == [
        'Button (1:30): fill #ff0000 → #00ff00, padding 0 8 → 0 16 0 24, Size "M" → "L"']
    assert swap_lines(swapped("M"), swapped("L", h=60)) == ['Button (1:30): size 80×32 → 120×60, Size "M" → "L"']
    # the same variant: every difference is this instance's
    assert swap_lines(swapped("M"), swapped("M", paddingLeft=24)) == ["Button (1:30): padding 0 8 → 0 8 0 24"]


@needs_node
def test_a_switch_leaves_out_what_the_new_component_brings_inside_it_too():
    # the label was overridden before and after: only what differs from the new variant is told
    assert swap_lines(swapped("M", text="Pay"), swapped("L", text="Pay")) == ['Button (1:30): Size "M" → "L"']
    assert swap_lines(swapped("M", text="Pay"), swapped("L", text="Send"))[1:] == \
        ['Button > Label (I1:30;5:20): text "Pay" → "Send"']
    # an override that didn't come along: the new component's text wasn't read, so it isn't guessed
    assert swap_lines(swapped("M", text="Pay"), swapped("L"))[1:] == [
        'Button > Label (I1:30;5:10): text was "Pay" (override gone with the swap)']


@needs_node
def test_a_layer_over_the_limit_is_noticed_without_walking_all_of_it():
    groups = [layer(f"2:{i}", "g", children=[layer(f"3:{i}:{j}", "r", "RECTANGLE") for j in range(50)])
              for i in range(20)]
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE",
                       "children": [layer("1:1", "Huge", children=groups)]}]}
    value, checks = read(spec, "1:1", max_layers=100)
    assert value["results"] == [{"id": "1:1", "name": "Huge", "type": "FRAME", "over": True}]
    assert checks <= 110  # not the 1 021 layers there are


@needs_node
def test_a_frame_that_runs_out_of_time_does_not_lose_the_others():
    big = layer("1:1", "Big", children=[layer(f"2:{i}", "r", "RECTANGLE") for i in range(300)])
    small = [layer(f"1:{i}", f"S{i}", children=[layer(f"3:{i}", "r", "RECTANGLE")]) for i in (2, 3)]
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": [big, *small]}]}
    spec["deadline"] = 500  # enough to size all three and to walk the small ones, not the big one
    value, _ = read(spec, "1:1", "1:2", "1:3")
    got = value["results"]
    assert [r["id"] for r in got] == ["1:1", "1:2", "1:3"]  # in the order asked, though read small ones first
    assert got[0]["late"] is True and "tree" not in got[0]
    assert got[1]["tree"] and got[2]["tree"]
    # nor does one that Figma fails to read
    value, _ = read(dict(spec, deadline=None, broken=["2:7"]), "1:1", "1:2")
    assert value["results"][0]["error"] == "boom" and value["results"][1]["tree"]


@needs_node
def test_done_reads_the_frames_of_the_changed_layers_within_its_limits():
    spec = design()
    value, _ = run_script(snapshots.read_code(["1:21", "1:30", "0:1", "9:99"], frames=True), spec)
    assert [r["id"] for r in value["results"]] == ["1:10"]  # the card, once; a gone layer is skipped
    over, _ = run_script(snapshots.read_code(["1:21"], frames=True, max_layers=2), spec)
    assert over["results"] == [{"id": "1:10", "name": "Card", "type": "FRAME", "over": True}]
    late, _ = run_script(snapshots.read_code(["1:21"], frames=True, budget=-1), spec)
    assert late["results"] == [{"id": "1:10", "name": "Card", "type": "FRAME", "late": True}]
    gone, _ = run_script(snapshots.read_code([], frames=True, also=["1:10", "8:8"]), spec)
    assert [r["id"] for r in gone["results"]] == ["1:10", "8:8"] and gone["results"][1]["gone"]


@needs_node
def test_done_keeps_at_most_ten_frames():
    frames = [layer(f"2:{i}", f"F{i}", children=[layer(f"3:{i}", "r", "RECTANGLE")]) for i in range(12)]
    spec = {"pages": [{"id": "0:1", "name": "P", "type": "PAGE", "children": frames}]}
    value, _ = run_script(snapshots.read_code([f"3:{i}" for i in range(12)], frames=True, max_roots=10), spec)
    assert len(value["results"]) == 10 and value["more"] == 2


@needs_node
def test_page_and_sel_expand_and_a_count_is_taken():
    spec = design()
    value, _ = run_script(snapshots.read_code(["page"], expand=True), spec)
    assert [r["id"] for r in value["results"]] == ["1:10"]  # the section's frames, not the section
    spec["selection"] = ["1:20", "1:30"]
    value, _ = run_script(snapshots.read_code(["sel"], count=["1:10"]), spec)
    assert [r["id"] for r in value["results"]] == ["1:20", "1:30"] and value["counts"] == {"1:10": 3}
    value, _ = run_script(snapshots.read_code(["7:7"]), spec)
    assert value["results"][0]["gone"] is True and "7:7" in value["results"][0]["error"]
    top, _ = run_script(snapshots.page_code(), spec)
    assert [(t["id"], t["parent"]) for t in top["top"]] == [("1:5", "0:1"), ("1:10", "1:5")]


# The same script as the plugin runs it, quick, on a stub where a layer's method never answers: it
# sits on the layer's prototype, non-writable, as in Figma, so the plugin's own gate meets it.
# Two seconds: a busy machine can spend 0.3 s before the first frame is read, and then there is nothing to keep.
PLUGIN_STUB = r"""
const [plugin, code] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const posted = [], byId = {};
const proto = {};
Object.defineProperty(proto, "getMainComponentAsync", { value: () => new Promise(() => {}) });
const page = { id: "0:1", type: "PAGE", name: "P", children: [] };
const node = (id, type, parent, children) => {
  const n = Object.assign(Object.create(proto), { id, name: "L" + id, type, parent, children,
    width: 10, height: 10, x: 0, y: 0, visible: true, overrides: [], componentProperties: {} });
  n.findAllWithCriteria = () => n.children.filter((c) => c.type === "INSTANCE");
  byId[id] = n;
  return n;
};
const first = node("1:10", "FRAME", page, []), second = node("1:20", "FRAME", page, []);
second.children.push(node("2:1", "INSTANCE", second, []));
page.children.push(first, second);
const figma = {
  root: { name: "Draft", children: [page] }, fileKey: "KEY", mixed: Symbol("mixed"), currentPage: page,
  skipInvisibleInstanceChildren: false, showUI() {}, on() {}, off() {}, commitUndo() {},
  ui: { onmessage: null, postMessage(m) { posted.push(m); } },
  getNodeById: (id) => byId[id] || null,
  getNodeByIdAsync: async (id) => byId[id] || null,
};
new Function("figma", "__html__", require("fs").readFileSync(plugin, "utf8"))(figma, "");
figma.ui.onmessage({ type: "exec", id: "1", code, quick: true, timeout: 2 }).then(() => {
  const reply = posted.find((m) => m.type === "result" || m.type === "error");
  console.log(JSON.stringify(reply.valueJson ? { value: JSON.parse(reply.valueJson) } : { error: reply.text }));
  process.exit(0);
});
"""


@needs_node
def test_a_method_that_never_answers_leaves_the_frames_already_read():
    plugin = os.path.join(os.path.dirname(__file__), "..", "plugin", "code.js")
    out = subprocess.run(["node", "-e", PLUGIN_STUB],
                         input=json.dumps([plugin, snapshots.read_code(["1:10", "1:20"])]),
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert "value" in got, got
    first, second = got["value"]["results"]
    assert first["id"] == "1:10" and first["tree"]
    assert second["id"] == "1:20" and second["late"] is True and "tree" not in second


# ─── the comparison ──────────────────────────────────────────────────────

def node(id, name=None, type="FRAME", **kw):
    return dict({"id": id, "name": name or id, "type": type, "x": 0, "y": 0, "w": 100, "h": 40}, **kw)


def solid(color, var=None):
    p = {"type": "SOLID", "color": color}
    if var:
        p["var"] = {"id": var[0], "name": var[1]}
    return p


def texts(before, after, **kw):
    """The changes of one layer, as text."""
    got = snapshots.compare(dict(node("1:1", "A"), **before), dict(node("1:1", "A"), **after), **kw)
    return [c["text"] for e in got for c in e["changes"]]


def text_node(chars="Buy", segs=None, **kw):
    seg_ = {"n": len(chars), "font": "Inter Regular", "size": 14, "lineHeight": "auto", "letterSpacing": "0%",
            "fills": [solid("#111111")]}
    return dict({"type": "TEXT", "text": dict({"chars": chars, "align": "LEFT", "valign": "TOP",
                                               "resize": "NONE", "segs": segs or [seg_]}, **kw)})


def a_seg(n, size=14, **kw):
    return dict({"n": n, "font": "Inter Regular", "size": size}, **kw)


GRAY, BLUE = ("V:g", "Gray/500"), ("V:b", "Blue/600")
AL = {"mode": "HORIZONTAL", "pad": [12, 12, 12, 12], "wrap": False, "gap": 8, "main": "MIN", "cross": "MIN"}


@pytest.mark.parametrize("before, after, expected", [
    ({}, {"name": "B"}, ['renamed "A" → "B"']),
    ({}, {"type": "COMPONENT"}, ["type FRAME → COMPONENT"]),
    ({}, {"visible": False}, ["hidden"]),
    ({"visible": False}, {}, ["shown"]),
    ({}, {"x": 10}, ["moved 0, 0 → 10, 0"]),
    ({}, {"w": 120}, ["size 100×40 → 120×40"]),
    ({}, {"w": 120, "vars": {"width": {"id": "V:w", "name": "Width/L"}}}, ["width 100 → Width/L"]),
    ({}, {"rot": 45}, ["rotation 0° → 45°"]),
    ({}, {"opacity": 0.5}, ["opacity 100% → 50%"]),
    ({}, {"blend": "MULTIPLY"}, ["blend mode pass through → multiply"]),
    # shares of 1 are compared finer than pixels
    ({"opacity": 0.1}, {"opacity": 0.11}, ["opacity 10% → 11%"]),
    ({}, {"opacity": 0.99}, ["opacity 100% → 99%"]),
    ({"opacity": 0.5, "vars": {"opacity": {"id": "V:o", "name": "Dim"}}},
     {"opacity": 0.51, "vars": {"opacity": {"id": "V:o", "name": "Dim"}}}, ["opacity Dim: value 50% → 51%"]),
    ({"fills": [dict(solid("#000000"), opacity=0.04)]}, {"fills": [dict(solid("#000000"), opacity=0.05)]},
     ["fill #000000 4% → #000000 5%"]),
    ({"fills": [{"type": "GRADIENT_LINEAR", "stops": [{"at": 0.5, "color": "#000000"}]}]},
     {"fills": [{"type": "GRADIENT_LINEAR", "stops": [{"at": 0.51, "color": "#000000"}]}]},
     ["fill linear gradient(#000000) changed"]),
    ({"fills": [{"type": "GRADIENT_LINEAR", "stops": [{"at": 0, "color": "#000000", "a": 0.5}]}]},
     {"fills": [{"type": "GRADIENT_LINEAR", "stops": [{"at": 0, "color": "#000000", "a": 0.49}]}]},
     ["fill linear gradient(#000000) changed"]),
    ({"effects": [{"type": "DROP_SHADOW", "color": "#000000", "alpha": 0.25}]},
     {"effects": [{"type": "DROP_SHADOW", "color": "#000000", "alpha": 0.26}]},
     ["effect drop shadow #000000 25% → drop shadow #000000 26%"]),
    ({}, {"radius": [8, 8, 8, 8]}, ["radius 0 → 8"]),
    ({"radius": [8, 8, 8, 8]}, {"radius": [8, 8, 0, 0]}, ["radius 8 → 8 8 0 0"]),
    ({}, {"clip": True}, ["clips content"]),
    ({"fills": [solid("#999999", GRAY)]}, {"fills": [solid("#0055ff", BLUE)]}, ["fill Gray/500 → Blue/600"]),
    ({"fills": [solid("#0055ff", BLUE)]}, {"fills": [solid("#0044ee", BLUE)]},
     ["fill Blue/600: value #0055ff → #0044ee"]),
    ({"fills": [solid("#999999")]}, {"fills": [solid("#999999", GRAY)]}, ["fill #999999 → Gray/500"]),
    ({}, {"fills": [solid("#ff0000")]}, ["fill added: #ff0000"]),
    ({"fills": [solid("#ff0000")]}, {}, ["fill removed (was #ff0000)"]),
    ({"fills": [solid("#000000")], "fillStyle": {"id": "S:1", "name": "Ink"}},
     {"fills": [solid("#ff0000")], "fillStyle": {"id": "S:2", "name": "Brand"}}, ["fill style Ink → Brand"]),
    ({"fills": [solid("#000000")], "fillStyle": {"id": "S:1", "name": "Ink"}},
     {"fills": [solid("#111111")], "fillStyle": {"id": "S:1", "name": "Ink"}},
     ["fill style Ink: value #000000 → #111111"]),
    ({"fills": [solid("#000000")]},
     {"fills": [{"type": "GRADIENT_LINEAR", "stops": [{"at": 0, "color": "#000000"},
                                                     {"at": 1, "color": "#ffffff"}]}]},
     ["fill #000000 → linear gradient(#000000, #ffffff)"]),
    ({"fills": "mixed"}, {"fills": [solid("#000000")]}, ["fill changed (mixed)"]),
    ({}, {"strokes": [solid("#000000")], "strokeWeight": [1, 1, 1, 1], "strokeAlign": "INSIDE"},
     ["stroke added: #000000 (1px, inside)"]),
    ({"strokes": [solid("#000000")], "strokeWeight": [1, 1, 1, 1], "strokeAlign": "INSIDE"},
     {"strokes": [solid("#000000")], "strokeWeight": [2, 2, 2, 2], "strokeAlign": "CENTER"},
     ["stroke weight 1 → 2", "stroke align inside → center"]),
    ({}, {"effects": [{"type": "DROP_SHADOW", "color": "#000000", "alpha": 0.25, "offset": [0, 4],
                       "radius": 8}]},
     ["effect added: drop shadow #000000 25% offset 0 4 blur 8"]),
    ({"effects": [{"type": "LAYER_BLUR", "radius": 4}]}, {"effects": [{"type": "LAYER_BLUR", "radius": 8}]},
     ["effect layer blur 4 → layer blur 8"]),
    ({"al": AL}, {"al": dict(AL, pad=[16, 16, 16, 16])}, ["padding 12 → 16"]),
    ({"al": AL}, {"al": dict(AL, pad=[8, 12, 8, 12])}, ["padding 12 → 8 12"]),
    ({"al": AL}, {"al": dict(AL, gap=12)}, ["gap 8 → 12"]),
    ({"al": AL}, {"al": dict(AL, mode="VERTICAL")}, ["layout horizontal → vertical"]),
    ({"al": AL}, {"al": dict(AL, wrap=True, crossGap=4)}, ["wraps"]),
    ({"al": AL}, {"al": dict(AL, main="CENTER", cross="CENTER")}, ["align start/start → center/center"]),
    ({}, {"al": AL}, ["auto layout added (horizontal, gap 8, padding 12)"]),
    ({"al": AL}, {}, ["auto layout removed (was horizontal)"]),
    ({"al": AL}, {"al": AL, "vars": {"paddingTop": {"id": "V:s", "name": "Space/3"}, "paddingLeft":
                                     {"id": "V:s", "name": "Space/3"}, "paddingRight": {"id": "V:s", "name":
                                     "Space/3"}, "paddingBottom": {"id": "V:s", "name": "Space/3"}}},
     ["padding 12 → Space/3"]),
    ({"sizing": ["FIXED", "FIXED"]}, {"sizing": ["HUG", "FIXED"]}, ["sizing fixed×fixed → hug×fixed"]),
    ({}, {"minmax": [200, None, None, None]}, ["min width none → 200"]),
    ({}, {"abs": True}, ["now placed by hand (absolute)"]),
    ({"con": ["MIN", "MIN"]}, {"con": ["MAX", "STRETCH"]},
     ["constraints left / top → right / top and bottom"]),
    (text_node(), text_node("Pay"), ['text "Buy" → "Pay"']),
    (text_node(), text_node(align="CENTER"), ["align left → center"]),
    (text_node(), text_node(resize="HEIGHT"), ["auto-resize none → height"]),
    (text_node(segs=[a_seg(3)]), text_node(segs=[a_seg(3, 16)]), ["size 14 → 16"]),
    (text_node(segs=[a_seg(3)]), text_node(segs=[a_seg(3, font="Inter Bold", lineHeight="20px",
                                                       letterSpacing="2%", case="UPPER", decoration="UNDERLINE")]),
     ["font Inter Regular → Inter Bold", "line height none → 20px", "letter spacing none → 2%",
      "case original → upper", "decoration none → underline"]),
    (text_node(segs=[a_seg(3, fills=[solid("#000000")])]), text_node(segs=[a_seg(3, fills=[solid("#ff0000")])]),
     ["fill #000000 → #ff0000"]),
    (text_node(segs=[a_seg(3, textStyle={"id": "T:1", "name": "Body"})]),
     text_node(segs=[a_seg(3, 16, textStyle={"id": "T:2", "name": "Title"})]), ["text style Body → Title"]),
    (text_node(segs=[a_seg(3, textStyle={"id": "T:1", "name": "Body"})]),
     text_node(segs=[a_seg(3, 16, textStyle={"id": "T:1", "name": "Body"})]), ["text style Body: size 14 → 16"]),
    (text_node(segs=[a_seg(1), a_seg(2, 20)]), text_node("Pay!", segs=[a_seg(2), a_seg(2, 20)]),
     ['text "Buy" → "Pay!"']),
    (text_node(segs=[a_seg(3)]), text_node("Pay!", segs=[a_seg(2), a_seg(2, 20)]),
     ['text "Buy" → "Pay!"', "size 14 → mixed (14, 20)"]),
    ({"inst": {"main": {"id": "1", "name": "Button"}, "props": {}}},
     {"inst": {"main": {"id": "2", "name": "Link"}, "props": {}}}, ["component Button → Link"]),
    ({"inst": {"main": {"id": "1", "name": "S=M"}, "set": {"id": "9", "name": "Button"},
               "props": {"S": {"v": "M"}, "Label#1:0": {"v": "Buy"}, "Icon#1:1": {"v": "star", "id": "7"},
                         "On#1:2": {"v": True}}}},
     {"inst": {"main": {"id": "2", "name": "S=L"}, "set": {"id": "9", "name": "Button"},
               "props": {"S": {"v": "L"}, "Label#1:0": {"v": "Pay"}, "Icon#1:1": {"v": "heart", "id": "8"},
                         "On#1:2": {"v": False}}}},
     ['S "M" → "L"', 'Label "Buy" → "Pay"', 'Icon "star" → "heart"', "On true → false"]),
])
def test_every_property_is_told(before, after, expected):
    assert texts(before, after) == expected


def test_a_long_text_is_cut_around_the_first_difference():
    a, b = "x" * 100 + "old" + "y" * 100, "x" * 100 + "new" + "y" * 100
    [line] = texts(text_node(a), text_node(b))
    assert "xold" in line and "xnew" in line and len(line) < 160


def test_a_number_that_only_rounds_differently_is_no_change():
    assert texts({"x": 1.0, "w": 100}, {"x": 1.019, "w": 100.01}) == []
    assert texts({"x": 1.0}, {"x": 1.03}) == ["moved 1, 0 → 1.03, 0"]
    assert texts({"opacity": 0.5}, {"opacity": 0.5001}) == []


def test_an_auto_layout_child_that_was_only_pushed_is_no_change():
    before = node("1:0", "F", al=AL, kids=[node("1:1", w=100, flow=True), node("1:2", x=108, flow=True)])
    after = node("1:0", "F", al=AL, kids=[node("1:1", w=140, flow=True), node("1:2", x=148, flow=True)])
    assert [e["id"] for e in snapshots.compare(before, after)] == ["1:1"]


def test_a_size_that_hugs_or_fills_is_no_change():
    hug = {"sizing": ["HUG", "FILL"]}
    assert texts(dict(hug), dict(hug, w=300, h=90)) == []
    assert texts({"sizing": ["HUG", "FIXED"]}, {"sizing": ["HUG", "FIXED"], "h": 90}) == ["size 100×40 → 100×90"]
    assert texts(text_node(resize="WIDTH_AND_HEIGHT"), dict(text_node("Pay", resize="WIDTH_AND_HEIGHT"), w=50)) \
        == ['text "Buy" → "Pay"']
    assert texts(text_node(resize="HEIGHT"), dict(text_node(resize="HEIGHT"), h=80)) == []


def test_a_group_moved_as_a_whole_is_one_change():
    def tree(dx, extra=0, w=50):
        return node("0:9", "F", kids=[node("1:0", "G", "GROUP", x=10 + dx, w=w, kids=[
            node("1:1", x=10 + dx), node("1:2", x=30 + dx + extra)])])
    [moved] = snapshots.compare(tree(0), tree(5))
    assert (moved["id"], [c["text"] for c in moved["changes"]]) == ("1:0", ["moved 10, 0 → 15, 0"])
    # one layer moved: the group's own place and size only follow it
    [one] = snapshots.compare(tree(0), tree(0, extra=10, w=60))
    assert one["id"] == "1:2"


def kids(*ids, **kw):
    return node("0:9", "F", kids=[node(i, **kw) for i in ids])


def test_order_counts_only_among_the_layers_that_stayed():
    assert [e["status"] for e in snapshots.compare(kids("1", "2", "3"), kids("1", "3"))] == ["removed"]
    assert [e["status"] for e in snapshots.compare(kids("1", "2"), kids("9", "1", "2"))] == ["added"]
    [swapped] = snapshots.compare(kids("1", "2", "3"), kids("2", "3", "1"))
    assert swapped["id"] == "1" and swapped["changes"][0]["text"] == "order 1st → 3rd of 3"


def test_an_added_or_removed_subtree_is_one_line_with_what_is_inside():
    sub = node("2:0", "Badge", kids=[node("2:1"), node("2:2", kids=[node("2:3")])])
    plain = node("0:9", "F", kids=[])
    full = node("0:9", "F", kids=[sub])
    [added] = snapshots.compare(plain, full)
    assert snapshots.entry_line(added) == "added: F > Badge (FRAME 2:0, 3 layers inside)"
    [removed] = snapshots.compare(full, plain)
    assert snapshots.entry_line(removed) == "removed: F > Badge (FRAME 2:0, 3 layers inside)"


def test_a_layer_moved_to_another_parent():
    before = node("0:9", "F", kids=[node("1", "Box", kids=[node("3", "Dot", x=5)]), node("2", "Bag", kids=[])])
    after = node("0:9", "F", kids=[node("1", "Box", kids=[]), node("2", "Bag", kids=[node("3", "Dot", x=90)])])
    [moved] = snapshots.compare(before, after)
    assert snapshots.entry_line(moved) == 'F > Bag > Dot (3): moved from "Box" into "Bag"'
    [top] = snapshots.compare(node("1", "A"), node("1", "A", x=40), {"id": "7", "name": "Old"},
                              {"id": "8", "name": "New"})
    assert [c["text"] for c in top["changes"]] == ['moved from "Old" into "New"']


def test_instance_overrides_new_reset_and_after_a_variant_switch():
    def override(fill, fields=("fills",)):
        return {"path": ["Badge"], "fields": list(fields), "state": node("I1;2", "Badge", fills=[solid(fill)]),
                "base": node("2", "Badge", fills=[solid("#ffffff")])}

    def instance(over=None, variant="M", key="I1;2"):
        inst = {"main": {"id": variant, "name": variant}, "set": {"id": "9", "name": "Chip"}, "props": {}}
        if over:
            inst["over"] = {key: over}
        return node("1", "Chip", "INSTANCE", inst=inst)

    def lines(a, b):
        return [snapshots.entry_line(e) for e in snapshots.compare(a, b)]

    assert lines(instance(), instance(override("#000000"))) == ["Chip > Badge (I1;2): fill #ffffff → #000000"]
    assert lines(instance(override("#000000")), instance()) == \
        ["Chip > Badge (I1;2): fill #000000 → #ffffff (override reset)"]
    # a variant gives the same layer another id: it is matched by its names, and only its change is told
    assert lines(instance(override("#000000")), instance(override("#000000"), "L", "I1;7")) \
        == ["Chip (1): component Chip / M → Chip / L"]
    # a field Figaro doesn't compare, such as locked, gives no line
    assert lines(instance(), instance(override("#000000", ("locked",)))) == []


def layer_override(path, fill, up=None, fields=("fills",)):
    x = {"path": path, "fields": list(fields), "state": node("s", path[-1], fills=[solid(fill)]),
         "base": node("b", path[-1], fills=[solid("#111111")])}
    if up:
        x["up"] = up
    return x


def a_list(over, nested=None):
    return node("1:9", "List", "INSTANCE",
                inst={"main": {"id": "5:0", "name": "List"}, "props": {}, "over": over, "nested": nested or {}})


def a_record_of(name, main):
    return {"path": [name], "main": {"id": main, "name": main}, "props": {}}


def test_an_override_moved_between_two_layers_of_one_name_is_two_changes():
    rows = {"I1:9;1:1": a_record_of("Item", "5:1"), "I1:9;1:2": a_record_of("Item", "5:1")}
    before = a_list({"I1:9;1:1;5:1": layer_override(["Item", "Label"], "#ff0000", "I1:9;1:1")}, rows)
    after = a_list({"I1:9;1:2;5:1": layer_override(["Item", "Label"], "#ff0000", "I1:9;1:2")}, rows)
    assert [snapshots.entry_line(e) for e in snapshots.compare(before, after)] == [
        "List > Item > Label (I1:9;1:2;5:1): fill #111111 → #ff0000",
        "List > Item > Label (I1:9;1:1;5:1): fill #ff0000 → #111111 (override reset)",
    ]


def two_rows(*over):
    """A list with a row of variant A and a row of variant B, the same before and after."""
    return a_list(dict(over), {"I1:9;1:1": a_record_of("Item", "6:0"), "I1:9;1:2": a_record_of("Item", "7:0")})


def red_in(row, color="#ff0000"):
    up = f"I1:9;1:{row}"
    return f"{up};{5 + row}:1", layer_override(["Item", "Label"], color, up)


@pytest.mark.parametrize("color", ["#ff0000", "#0000ff"])
def test_rows_of_other_variants_are_other_layers_when_nothing_was_swapped(color):
    out = snapshots.compare(two_rows(red_in(1)), two_rows(red_in(2, color)))
    assert [snapshots.entry_line(e) for e in out] == [
        f"List > Item > Label (I1:9;1:2;7:1): fill #111111 → {color}",
        "List > Item > Label (I1:9;1:1;6:1): fill #ff0000 → #111111 (override reset)",
    ]


def test_a_reset_next_to_another_variant_is_not_called_a_swap():
    def renamed(row):
        x = {"path": ["Item"], "fields": ["name"], "state": node("s", "Item"), "base": node("b", "Item")}
        return f"I1:9;1:{row}", x

    kept = (renamed(1), renamed(2))
    [line] = [snapshots.entry_line(e) for e in snapshots.compare(two_rows(*kept, red_in(1)), two_rows(*kept))]
    assert line == "List > Item > Label (I1:9;1:1;6:1): fill #ff0000 → #111111 (override reset)"


# ─── nested instances ─────────────────────────────────────────────────────

# A card instance with a button (a text property and a boolean one; Size=M and L) and an icon
# behind the card's swap property, in the shapes Figma gives: `overrides` never names a nested
# swap or variant switch.

def label(id, chars, fill="#000000", **kw):
    return layer(id, "Label", "TEXT", characters=chars, textAlignHorizontal="LEFT", textAlignVertical="TOP",
                 textAutoResize="NONE", segments=[seg(chars, fill=fill)], **kw)


def button_props(size="M", text="Buy", star=True):
    return {"Size": {"type": "VARIANT", "value": size}, "Text#1:0": {"type": "TEXT", "value": text},
            "Star#1:1": {"type": "BOOLEAN", "value": star}}


def icon(id, which="A", fill="#000000", at=None, **kw):
    """An instance of Icon A or B; `at`: what its sublayer's id starts with."""
    n = {"A": "6:1", "B": "6:2"}[which]
    return layer(id, "Icon " + which, "INSTANCE", main=n, componentProperties={}, overrides=[],
                 children=[label(f"{at or id};{n}1", which, fill)], **kw)


def button(id, size="M", text="Buy", star=True, inner=None, **kw):
    main = {"M": "7:1", "L": "7:2"}[size]
    kids = [label(f"{id};{main}1", text)]
    if inner:
        kids.append(icon(f"{id};{main}2", inner))
    return layer(id, "Button", "INSTANCE", main=main, componentProperties=button_props(size, text, star),
                 overrides=[], children=kids, **kw)


def card(size="M", text="Buy", which="A", prop="A", fill="#000000", overrides=(), inner=None, star=True,
         main="8:1", nested=None):
    """A frame with a card instance. `which`: the icon it shows; `prop`: what the card's swap
    property says."""
    ids = {"8:1": ("I1:40;8:2", "I1:40;8:3"), "8:4": ("I1:40;8:5", "I1:40;8:6")}[main]
    kids = [button(ids[0], size, text, star, inner, **(nested or {})),
            icon(ids[1], which, fill, componentPropertyReferences={"mainComponent": "Icon#9:1"})]
    instance = layer("1:40", "Card", "INSTANCE", main=main, overrides=list(overrides), children=kids,
                     componentProperties={"Icon#9:1": {"type": "INSTANCE_SWAP",
                                                       "value": {"A": "6:1", "B": "6:2"}[prop]}})

    def component(id, name, size, ids, inner=None):
        return layer(id, name, "COMPONENT", componentProperties={}, children=[
            button(ids[0], size, "Buy", True, inner),
            icon(ids[1], "A", componentPropertyReferences={"mainComponent": "Icon#9:1"})])

    library = [
        {"id": "7:0", "name": "Button", "type": "COMPONENT_SET", "children": [
            layer("7:1", "Size=M", "COMPONENT", children=[label("7:11", "Buy")]),
            layer("7:2", "Size=L", "COMPONENT", children=[label("7:21", "Buy")])]},
        layer("6:1", "Icon A", "COMPONENT", children=[label("6:11", "A")]),
        layer("6:2", "Icon B", "COMPONENT", children=[label("6:21", "B")]),
        component("8:1", "Card", "M", ("8:2", "8:3"), inner),
        component("8:4", "Card compact", "L", ("8:5", "8:6"), inner and "B")]
    frame = layer("1:10", "Frame", children=[instance])
    return {"pages": [{"id": "0:1", "name": "Page 1", "type": "PAGE", "children": [frame]}], "library": library}


def told(before, after):
    trees = [read(spec, own=own)[0]["results"][0]["tree"] for spec, own in ((before, False), (after, True))]
    return [snapshots.entry_line(e) for e in snapshots.compare(*trees)]


def override(id, *fields):
    return {"id": id, "overriddenFields": list(fields)}


BLUE_HEX = "#0000ff"
INSIDE = "Frame > Card"


@needs_node
@pytest.mark.parametrize("before, after, expected", [
    ({}, {}, []),
    # a variant of the nested button, by setProperties
    ({}, {"size": "L"}, [f'{INSIDE} > Button (I1:40;8:2): Size "M" → "L"']),
    # swapped by the card's own property: one line, the card's
    ({}, {"which": "B", "prop": "B"}, [f'{INSIDE} (1:40): Icon "Icon A" → "Icon B"']),
    # by swapComponent: only the nested instance changed
    ({}, {"which": "B"}, [f"{INSIDE} > Icon A (I1:40;8:3): component Icon A → Icon B"]),
    # an override inside came along under the new id
    ({"fill": BLUE_HEX, "overrides": [override("I1:40;8:3;6:11", "fills")]},
     {"which": "B", "fill": BLUE_HEX, "overrides": [override("I1:40;8:3;6:21", "fills")]},
     [f"{INSIDE} > Icon A (I1:40;8:3): component Icon A → Icon B"]),
    # it didn't come along
    ({"fill": BLUE_HEX, "overrides": [override("I1:40;8:3;6:11", "fills")]}, {"which": "B"},
     [f"{INSIDE} > Icon A (I1:40;8:3): component Icon A → Icon B",
      f"{INSIDE} > Icon A > Label (I1:40;8:3;6:11): fill was {BLUE_HEX} (override gone with the swap)"]),
    # made after the swap: told against the new component's own
    ({}, {"which": "B", "fill": BLUE_HEX, "overrides": [override("I1:40;8:3;6:21", "fills")]},
     [f"{INSIDE} > Icon A (I1:40;8:3): component Icon A → Icon B",
      f"{INSIDE} > Icon B > Label (I1:40;8:3;6:21): fill #000000 → {BLUE_HEX}"]),
    # a text property, or text typed into the nested button
    ({}, {"text": "Pay", "overrides": [override("I1:40;8:2", "componentProperties")]},
     [f'{INSIDE} > Button (I1:40;8:2): Text "Buy" → "Pay"']),
    ({"text": "Pay", "overrides": [override("I1:40;8:2", "componentProperties")]},
     {"text": "Go", "overrides": [override("I1:40;8:2", "componentProperties")]},
     [f'{INSIDE} > Button (I1:40;8:2): Text "Pay" → "Go"']),
    ({"text": "Pay", "overrides": [override("I1:40;8:2", "componentProperties")]}, {},
     [f'{INSIDE} > Button (I1:40;8:2): Text "Pay" → "Buy"']),
    ({}, {"star": False, "overrides": [override("I1:40;8:2", "componentProperties")]},
     [f"{INSIDE} > Button (I1:40;8:2): Star true → false"]),
    # hidden, or its opacity, comes with the overrides; a property with it shares the line
    ({}, {"nested": {"visible": False}, "overrides": [override("I1:40;8:2", "visible")]},
     [f"{INSIDE} > Button (I1:40;8:2): hidden"]),
    ({}, {"size": "L", "nested": {"opacity": 0.5}, "overrides": [override("I1:40;8:2", "opacity")]},
     [f'{INSIDE} > Button (I1:40;8:2): Size "M" → "L", opacity 100% → 50%']),
    # an icon inside the button: what the new size brings isn't told, what is set on top is
    ({"inner": "A"}, {"inner": "A", "size": "L"}, [f'{INSIDE} > Button (I1:40;8:2): Size "M" → "L"']),
    # another card component: its nested layers came with it
    ({}, {"main": "8:4", "size": "L"}, [f"{INSIDE} (1:40): component Card → Card compact"]),
    ({}, {"main": "8:4", "size": "L", "text": "Pay"},
     [f"{INSIDE} (1:40): component Card → Card compact", f'{INSIDE} > Button (I1:40;8:5): Text "Buy" → "Pay"']),
])
def test_diff_tells_what_happened_to_a_nested_instance(before, after, expected):
    assert told(card(**before), card(**after)) == expected


@needs_node
def test_the_script_records_every_nested_instance():
    spec = card(inner="A", nested={"visible": False})
    spec["skip"] = True  # a script before left the hidden layers of instances off
    value, _ = read(spec)
    nested = value["results"][0]["tree"]["kids"][0]["inst"]["nested"]
    assert sorted(nested) == ["I1:40;8:2", "I1:40;8:2;7:12", "I1:40;8:3"]
    deep = nested["I1:40;8:2;7:12"]
    assert deep["path"] == ["Button", "Icon A"] and deep["up"] == "I1:40;8:2"
    assert deep["main"] == {"id": "6:1", "name": "Icon A"}
    assert nested["I1:40;8:2"]["set"] == {"id": "7:0", "name": "Button"} and "up" not in nested["I1:40;8:2"]
    assert nested["I1:40;8:3"]["ref"] == "Icon#9:1"
    # the plugin's switch is left as it was
    assert stub_run(snapshots.read_code(["1:10"]), spec)["skip"] is True


# A library's component: its layers have ids of this file, the ids after the ";" are those of the
# library's own file, and getNodeById finds nothing by them.
def box(id, name="Bg", type="RECTANGLE", fill="#000000", **kw):
    return layer(id, name, type, fills=[paint(fill)], **kw)


def library_case(child, twin, fields=("fills",), library=()):
    """An instance "1:50" of the library's "6:30", with `child` overridden; `twin`: the
    component's layer at the same place."""
    instance = layer("1:50", "Card", "INSTANCE", main="6:30", componentProperties={},
                     children=[child], overrides=[override(child["id"], *fields)])
    frame = layer("1:10", "Frame", children=[instance])
    return {"pages": [{"id": "0:1", "name": "Page 1", "type": "PAGE", "children": [frame]}],
            "library": [layer("6:30", "Card", "COMPONENT", componentProperties={}, children=[twin]),
                        *library]}


def base_of(spec, id, **kw):
    """The component's values the script took for the override of `id`, or None."""
    tree = read(spec, **kw)[0]["results"][0]["tree"]
    return tree["kids"][0]["inst"]["over"][id].get("base")


def fill_of(state):
    return state["fills"][0]["color"] if state else None


@needs_node
def test_a_library_component_s_layer_is_found_by_its_place():
    spec = library_case(box("I1:50;23:529", fill="#ff0000"), box("6:31"))
    assert fill_of(base_of(spec, "I1:50;23:529")) == "#000000"
    # the component can't be found by its own id either: the one the instance gives is read
    assert fill_of(base_of(dict(spec, hideFromSync=["6:30", "6:31"]), "I1:50;23:529")) == "#000000"


@needs_node
def test_diff_tells_a_library_component_s_old_value_when_a_layer_is_overridden_or_reset():
    before = library_case(box("I1:50;23:529"), box("6:31"))
    before["pages"][0]["children"][0]["children"][0]["overrides"] = []
    after = library_case(box("I1:50;23:529", fill="#ff0000"), box("6:31"))
    [changed] = told(before, after)
    assert "fill #000000 → #ff0000" in changed
    [reset] = told(after, before)
    assert "fill #ff0000 → #000000" in reset


@needs_node
def test_a_layer_in_a_library_component_s_nested_instance_is_the_component_s_own():
    def row(id, at, fill):  # an instance of the library's "9:1"
        return layer(id, "Row", "INSTANCE", main="9:1", componentProperties={}, overrides=[],
                     children=[box(f"{at};45:406", fill=fill)])

    nested = layer("9:1", "Row", "COMPONENT", componentProperties={}, children=[box("9:2", fill="#111111")])
    spec = library_case(row("I1:50;387:5612", "I1:50;387:5612", "#ff0000"), row("6:33", "I6:33", "#00ff00"),
                        library=[nested])
    spec["pages"][0]["children"][0]["children"][0]["overrides"] = [override("I1:50;387:5612;45:406", "fills")]
    # with the component's own override of it, not what "Row" has
    assert fill_of(base_of(spec, "I1:50;387:5612;45:406")) == "#00ff00"
    # "Row" swapped for another in this instance: what is at its place is no longer the same layer
    spec["pages"][0]["children"][0]["children"][0]["children"][0]["main"] = "9:5"
    spec["library"].append(layer("9:5", "Tab", "COMPONENT", componentProperties={}, children=[box("9:6")]))
    assert base_of(spec, "I1:50;387:5612;45:406") is None


@needs_node
def test_an_override_of_a_library_component_s_nested_instance_has_its_base():
    def row(id, **kw):
        return layer(id, "Row", "INSTANCE", main="9:1", componentProperties={}, overrides=[],
                     children=[box(f"{id};45:406")], **kw)

    spec = library_case(row("I1:50;61956:119957", opacity=0.5), row("6:31"), fields=["opacity"], library=[
        layer("9:1", "Row", "COMPONENT", componentProperties={}, children=[box("9:2")])])
    base = base_of(spec, "I1:50;61956:119957")
    assert base["id"] == "6:31" and "opacity" not in base


@needs_node
@pytest.mark.parametrize("child, twin, fields, found", [
    # moved or renamed in the component since: not surely the same layer
    ({"name": "Bg"}, {"name": "Line"}, ["fills"], False),
    ({"name": "Bg"}, {"type": "ELLIPSE"}, ["fills"], False),
    # renamed in the instance: the override says so
    ({"name": "Mine"}, {"name": "Bg"}, ["fills", "name"], True),
    # a text is named by its characters, unless the component's was named by hand
    ({"name": "Pay", "type": "TEXT"}, {"name": "Buy", "type": "TEXT"}, ["characters"], True),
    ({"name": "Pay", "type": "TEXT"}, {"name": "Buy", "type": "TEXT", "autoRename": False},
     ["characters"], False),
])
def test_a_layer_that_may_be_another_gives_no_base(child, twin, fields, found):
    spec = library_case(box("I1:50;23:529", **child), box("6:31", **twin), fields)
    assert (base_of(spec, "I1:50;23:529") is not None) is found


@needs_node
def test_a_component_with_other_layers_than_the_instance_gives_no_base():
    spec = library_case(box("I1:50;23:529"), box("6:31"))
    spec["library"][0]["children"].insert(0, box("6:32"))  # one more, so the places don't pair
    assert base_of(spec, "I1:50;23:529") is None


@needs_node
def test_a_script_before_that_left_hidden_layers_off_doesn_t_fail_the_read():
    spec = card(inner="A", nested={"visible": False},
                overrides=[override("I1:40;8:2", "visible"), override("I1:40;8:2;7:12;6:11", "fills")])
    spec["skip"] = True
    for code in (snapshots.read_code(["1:10"]), snapshots.read_code(["1:10"], own=True),
                 snapshots.read_code(["1:40"], frames=True, max_roots=10)):
        got = stub_run(code, spec)
        [result] = got["r"]["results"]
        assert "error" not in result, result
        inst = result["tree"]["kids"][0]["inst"]
        assert sorted(inst["nested"]) == ["I1:40;8:2", "I1:40;8:2;7:12", "I1:40;8:3"]
        assert sorted(inst["over"]) == ["I1:40;8:2", "I1:40;8:2;7:12;6:11"]
        assert got["skip"] is True  # as the script before left it
    # a script that ends with a throw puts it back too
    got = stub_run(snapshots.read_code(["1:10", "1:10"]), dict(spec, deadline=1))
    assert got["error"].startswith("aborted:") and got["skip"] is True


@needs_node
def test_nested_instances_count_to_the_layer_limit():
    # a frame, an instance in it and three instances inside that one
    assert "over" not in read(card(inner="A"), max_layers=5)[0]["results"][0]
    assert read(card(inner="A"), max_layers=4)[0]["results"][0]["over"] is True


@needs_node
def test_the_script_names_the_nested_instance_above_an_override():
    spec = card(overrides=[override("I1:40;8:3;6:11", "fills"), override("I1:40;8:2", "opacity")])
    over = read(spec)[0]["results"][0]["tree"]["kids"][0]["inst"]["over"]
    assert over["I1:40;8:3;6:11"]["up"] == "I1:40;8:3" and "up" not in over["I1:40;8:2"]
    assert over["I1:40;8:3;6:11"]["base"]["id"] == "6:11"


def test_two_nested_instances_of_one_name_are_each_told_against_their_own():
    def icon_of(which):
        return {"path": ["Icon"], "main": {"id": which, "name": which}, "props": {}}

    def a_card(main, left, right, first):
        return node("1:9", "Card", "INSTANCE", inst={
            "main": {"id": main, "name": main}, "props": {}, "ownNested": [icon_of("A"), icon_of("B")],
            "nested": {f"I1:9;{first}": icon_of(left), f"I1:9;{first + 1}": icon_of(right)}})

    def lines(after):
        return [snapshots.entry_line(e) for e in snapshots.compare(a_card("5:1", "C", "C", 1), after)]

    assert lines(a_card("5:2", "A", "B", 3))[1:] == []  # both came with the card's new component
    assert lines(a_card("5:2", "B", "B", 3))[1:] == ["Card > Icon (I1:9;3): component C → B"]


# ─── the files ───────────────────────────────────────────────────────────

def a_record(node_id="1:10", tree=None, taken=None, **kw):
    r = {"version": snapshots.VERSION, "taken": taken or time.time(), "how": "snap", "by": None,
         "file": "Draft", "fileKey": KEY, "node": node_id, "page": {"id": "0:1", "name": "Page 1"},
         "parent": {"id": "0:1", "name": "Page 1", "type": "PAGE"}, "top": True, "pageTop": [node_id],
         "tree": tree or node(node_id, "Card")}
    return dict(r, **kw)


def test_snapshots_are_private_files_and_one_a_layer():
    snapshots.save(KEY, [a_record()])
    snapshots.save(KEY, [a_record(tree=node("1:10", "Card", kids=[node("I1:2;3:4")]))])
    [path] = snapshots.folder(KEY).iterdir()
    assert path.name == "1-10.json"
    assert snapshots.path_of(KEY, "I1:2;3:4").name == "I1-2_3-4.json"
    record, why = snapshots.load(KEY, "1:10")
    assert why is None and record["tree"]["kids"][0]["id"] == "I1:2;3:4"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert path.parent.parent.stat().st_mode & 0o777 == 0o700
    assert snapshots.holding(KEY, ["I1:2;3:4"]) == (["1:10"], True)
    assert snapshots.holding(KEY, ["3:4"]) == ([], True)
    assert snapshots.find_inside(KEY, "I1:2;3:4")["node"] == "1:10"


def test_a_file_without_a_key_goes_by_its_name_and_a_hash_of_it():
    assert snapshots.file_id(KEY, "x") == KEY
    a, b = snapshots.file_id(None, "Σχέδιο"), snapshots.file_id(None, "Δοκιμή")
    assert a != b and a.startswith("name-_-") and snapshots.file_id(None, "Σχέδιο") == a
    assert snapshots.file_id(None, "My draft") != snapshots.file_id(None, "My_draft")
    assert len(snapshots.file_id(None, "x" * 900)) < 80
    # what is no Figma key never becomes a path
    for bad in ("..", "a/b", "K" * 21):
        assert snapshots.file_id(bad, "x").startswith("name-x-")


@pytest.mark.parametrize("content", ["{", "[1]", '{"version": 2}', "\xff"])
def test_a_broken_snapshot_is_reported_not_used(content):
    snapshots.folder(KEY).mkdir(parents=True)
    snapshots.path_of(KEY, "1:10").write_bytes(content.encode("latin-1"))
    record, why = snapshots.load(KEY, "1:10")
    assert record is None and ("broken" in why or "can't be read" in why)
    records, broken = snapshots.load_all(KEY)
    assert records == [] and len(broken) == 1


def test_old_snapshots_and_those_past_sixty_go():
    old = time.time() - (snapshots.KEEP_DAYS + 1) * 86400
    snapshots.save("OTHER", [a_record("9:9")])
    os.utime(snapshots.path_of("OTHER", "9:9"), (old, old))
    snapshots.save(KEY, [a_record(f"1:{i}") for i in range(30)])
    past = time.time() - 1000
    for path in snapshots.folder(KEY).iterdir():
        os.utime(path, (past, past))
    snapshots.save(KEY, [a_record(f"2:{i}") for i in range(40)])
    names = {p.name for p in snapshots.folder(KEY).iterdir()}
    assert len(names) == snapshots.KEEP_PER_FILE
    assert {f"2-{i}.json" for i in range(40)} <= names
    assert not snapshots.folder("OTHER").exists()  # the old one, and its empty folder


def test_a_write_that_fails_leaves_no_half_file(monkeypatch):
    def full(*a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(snapshots.os, "replace", full)
    with pytest.raises(OSError):
        snapshots.save(KEY, [a_record()])
    assert list(snapshots.folder(KEY).iterdir()) == []


class Clock:
    """_clock for the test: time passes only when a snapshot's text is looked through."""

    def __init__(self, monkeypatch, per_file):
        self.now, self.looks = 100.0, 0
        named = snapshots._named

        def look(text):
            self.looks += 1
            self.now += per_file
            return named(text)

        monkeypatch.setattr(snapshots, "_clock", lambda: self.now)
        monkeypatch.setattr(snapshots, "_named", look)


def many_snapshots():
    snapshots.save(KEY, [a_record(f"1:{i}", tree=node(f"1:{i}", "F", kids=[node(f"2:{i}")])) for i in range(30)])


def done_with(clock_per_file, monkeypatch, **snap):
    many_snapshots()
    clock = Clock(monkeypatch, clock_per_file)
    calls = []

    def request(method, path, payload, timeout):
        calls.append((payload, timeout))
        return 200, answer(result())

    lines = snapshots.after_done(dict({"fileKey": KEY, "changed": ["2:1", "2:2"], "removed": []}, **snap), request)
    return clock, calls, lines


def test_done_looks_once_through_each_old_snapshot(monkeypatch):
    clock, [(payload, timeout)], lines = done_with(0.001, monkeypatch)
    assert clock.looks == 30  # once a file, however many layers changed
    assert timeout == pytest.approx(snapshots.DONE_WAIT - 0.03)
    assert lines and "not everything" not in lines[0]


def test_done_stops_looking_in_time_and_leaves_the_read_the_rest(monkeypatch):
    clock, [(payload, timeout)], lines = done_with(0.3, monkeypatch)
    assert clock.looks == 3  # it had 0.7 s of the 3 for that
    assert timeout == pytest.approx(3 - 0.9) and payload["timeout"] == pytest.approx(3 - 0.9)
    assert "not everything you changed was kept" in lines[0] and "figaro snap <frame>" in lines[0]


def test_done_sends_nothing_when_the_time_is_gone(monkeypatch):
    clock, calls, lines = done_with(5, monkeypatch)
    assert clock.looks == 1 and calls == []
    assert "the 3 s were gone" in lines[0] and "from before these changes" in lines[0]


# ─── snap and diff, the commands ─────────────────────────────────────────

def result(node_id="1:10", tree=None, **kw):
    r = {"id": node_id, "name": "Card", "type": "FRAME", "page": {"id": "0:1", "name": "Page 1"},
         "parent": {"id": "0:1", "name": "Page 1", "type": "PAGE"}, "top": True, "chain": [],
         "tree": tree or node(node_id, "Card")}
    return dict(r, **kw)


def answer(*results, **kw):
    return {"ok": True, "value": dict({"fileKey": KEY, "file": "Draft", "results": list(results),
                                       "more": 0, "pageTops": {"0:1": ["1:10"]}, "counts": {}}, **kw)}


def test_snap_keeps_the_layer_and_says_so(monkeypatch, capsys):
    code, out, err, calls = cli(monkeypatch, capsys, "snap", "1:10", bridge_reply=answer(result()))
    assert code == 0
    assert 'kept how "Card" FRAME 1:10 looks now (1 layer)' in out and "figaro diff" in err
    assert calls[0]["quick"] is True
    record, _ = snapshots.load(KEY, "1:10")
    assert (record["how"], record["top"], record["pageTop"]) == ("snap", True, ["1:10"])


def test_snap_refuses_a_layer_over_the_limit_and_the_file_alias(monkeypatch, capsys):
    reply = answer({"id": "1:10", "name": "Huge", "type": "FRAME", "over": True},
                   {"id": "1:11", "gone": True, "error": "no node 1:11"}, result("1:12"))
    code, out, err, _ = cli(monkeypatch, capsys, "snap", "1:10", "1:11", "1:12", bridge_reply=reply)
    assert code == 1
    assert "over 20000 layers: snap the frames inside it" in err and "no node 1:11" in err
    assert snapshots.load(KEY, "1:12")[0] and snapshots.load(KEY, "1:10") == (None, None)
    code, _, _, calls = cli(monkeypatch, capsys, "snap", "file", bridge_reply=answer())
    assert code != 0 and not calls


def test_diff_compares_with_the_snapshot_and_keeps_it(monkeypatch, capsys):
    snapshots.save(KEY, [a_record(by="designer", how="done",
                                    tree=node("1:10", "Card", fills=[solid("#999999", GRAY)]))])
    before = snapshots.path_of(KEY, "1:10").read_bytes()
    reply = answer(result(tree=node("1:10", "Card", fills=[solid("#0055ff", BLUE)])))
    for _ in range(2):  # diff never changes the snapshot: it can run again
        code, out, _, calls = cli(monkeypatch, capsys, "diff", "1:10", bridge_reply=reply)
        assert code == 0 and calls[0]["quick"] is True
    assert "figaro done by designer: 1 layer changed" in out
    assert "may be the designer's changes or another agent's" in out
    assert "Card (1:10): fill Gray/500 → Blue/600" in out
    assert out.count("figma.com") == 1
    assert snapshots.path_of(KEY, "1:10").read_bytes() == before


def test_diff_with_no_changes_is_one_line(monkeypatch, capsys):
    snapshots.save(KEY, [a_record()])
    code, out, _, _ = cli(monkeypatch, capsys, "diff", "1:10", bridge_reply=answer(result()))
    assert code == 0 and out.startswith('no changes in "Card" FRAME 1:10 since ') and out.count("\n") == 1


def test_diff_uses_an_ancestor_s_snapshot_for_the_part_asked(monkeypatch, capsys):
    inner = node("1:20", "Button", al=AL, kids=[node("1:21", "Label")])
    tree = node("1:10", "Card", kids=[inner, node("1:30", "Other")])
    snapshots.save(KEY, [a_record(tree=tree)])
    now = copy.deepcopy(inner)
    now["al"] = dict(AL, gap=16)
    asked = result("1:20", tree=now, name="Button", top=False, parent={"id": "1:10", "name": "Card"},
                   chain=[{"id": "1:10", "name": "Card", "type": "FRAME"}])
    code, out, _, _ = cli(monkeypatch, capsys, "diff", "1:20", bridge_reply=answer(asked))
    assert code == 0
    assert '(within the snapshot of "Card" FRAME 1:10)' in out and "Button (1:20): gap 8 → 16" in out
    assert "Other" not in out
    # a layer the ancestor's snapshot didn't have yet
    fresh = result("1:40", name="New", top=False, tree=node("1:40", "New"),
                   chain=[{"id": "1:10", "name": "Card", "type": "FRAME"}])
    _, out, _, _ = cli(monkeypatch, capsys, "diff", "1:40", bridge_reply=answer(fresh))
    assert "added: New (FRAME 1:40)" in out


def test_diff_of_a_layer_inside_an_instance_compares_the_instance(monkeypatch, capsys):
    chip = node("1:30", "Chip", "INSTANCE", inst={"main": {"id": "5:2", "name": "Chip"}, "props": {}})
    snapshots.save(KEY, [a_record(tree=node("1:10", "Card", kids=[chip]))])
    inside = result("I1:30;5:3", name="Badge", type="TEXT", top=False, chain=[
        {"id": "1:30", "name": "Chip", "type": "INSTANCE"}, {"id": "1:10", "name": "Card", "type": "FRAME"}],
        tree=node("I1:30;5:3", "Badge", "TEXT"))
    now = copy.deepcopy(chip)
    now["w"] = 140
    instance = result("1:30", name="Chip", type="INSTANCE", top=False, tree=now, parent={"id": "1:10", "name": "Card"},
                      chain=[{"id": "1:10", "name": "Card", "type": "FRAME"}])
    fake = FakeBridge(answer(inside), answer(instance))
    code, out, err, calls = cli(monkeypatch, capsys, "diff", "I1:30;5:3", bridge_reply=fake)
    assert code == 0 and len(calls) == 2
    assert "is inside an instance" in err and "Chip (1:30): size 100×40 → 140×40" in out


def test_a_text_bound_to_another_variable_is_told():
    a = dict(text_node(), vars={"characters": {"id": "V:1", "name": "copy/buy"}})
    b = dict(text_node(), vars={"characters": {"id": "V:2", "name": "copy/pay"}})
    assert texts(a, b) == ["text variable copy/buy → copy/pay"]


def test_diff_without_a_snapshot_or_with_a_broken_one(monkeypatch, capsys):
    code, out, err, _ = cli(monkeypatch, capsys, "diff", "1:10", bridge_reply=answer(result()))
    assert code == 1 and "figaro snap" in err and not out
    snapshots.folder(KEY).mkdir(parents=True)
    snapshots.path_of(KEY, "1:10").write_text("{", encoding="utf-8")
    code, _, err, _ = cli(monkeypatch, capsys, "diff", "1:10", bridge_reply=answer(result()))
    assert code == 1 and "is broken" in err and "figaro snap" in err


def test_diff_of_a_removed_layer_and_of_one_never_there(monkeypatch, capsys):
    snapshots.save(KEY, [a_record(tree=node("1:10", "Card", kids=[node("1:20", "Button", kids=[node("1:21")])]))])
    gone = answer({"id": "1:20", "gone": True, "error": "no node 1:20"})
    code, out, _, _ = cli(monkeypatch, capsys, "diff", "1:20", bridge_reply=gone)
    assert code == 0 and "removed: Button (FRAME 1:20, 1 layer inside)" in out
    code, _, err, _ = cli(monkeypatch, capsys, "diff", "7:7",
                          bridge_reply=answer({"id": "7:7", "gone": True, "error": "no node 7:7"}))
    assert code == 1 and "no node 7:7" in err


def test_diff_prints_sixty_layers_unless_all_and_json_has_the_data(monkeypatch, capsys):
    before = node("1:10", "Card", kids=[node(f"2:{i}", f"r{i}") for i in range(70)])
    after = node("1:10", "Card", kids=[node(f"2:{i}", f"r{i}", x=5) for i in range(70)])
    snapshots.save(KEY, [a_record(tree=before)])
    reply = answer(result(tree=after))
    _, out, _, _ = cli(monkeypatch, capsys, "diff", "1:10", bridge_reply=reply)
    assert "70 layers changed" in out and out.count("moved 0, 0") == 60 and "… 10 more layers: --all" in out
    _, out, _, _ = cli(monkeypatch, capsys, "diff", "1:10", "--all", bridge_reply=reply)
    assert out.count("moved 0, 0") == 70
    _, out, _, _ = cli(monkeypatch, capsys, "diff", "1:10", "--json", bridge_reply=reply)
    data = json.loads(out)
    assert data["totals"] == {"changed": 70, "added": 0, "removed": 0} and len(data["layers"]) == 70
    assert data["layers"][0]["changes"][0] == {"prop": "position", "from": "0, 0", "to": "5, 0",
                                               "text": "moved 0, 0 → 5, 0"}
    assert data["since"]["how"] == "snap"


def test_diff_page_compares_every_snapped_frame_and_names_new_ones(monkeypatch, capsys):
    snapshots.save(KEY, [
        a_record(pageTop=["1:10", "1:50", "1:60"], taken=time.time() - 60),
        a_record("1:50", tree=node("1:50", "Old"), pageTop=["1:10", "1:50", "1:60"]),
        a_record("1:21", tree=node("1:21", "Inner"), top=False),
    ])
    page = {"ok": True, "value": {"fileKey": KEY, "file": "Draft", "page": {"id": "0:1", "name": "Page 1"},
                                  "top": [{"id": i, "name": n, "type": "FRAME", "parent": "0:1"} for i, n in
                                          (("1:10", "Card"), ("1:60", "Was there"), ("1:70", "Fresh"))]}}
    read_ = answer(result(tree=node("1:10", "Card", w=120)), {"id": "1:50", "gone": True},
                   counts={"1:70": 4})
    fake = FakeBridge(page, read_)
    code, out, _, calls = cli(monkeypatch, capsys, "diff", "page", bridge_reply=fake)
    assert code == 0 and len(calls) == 2
    assert 'page "Page 1": 2 snapped layers' in out
    assert "1 layer changed, 1 added, 1 removed" in out
    assert "Card (1:10): size 100×40 → 120×40" in out and "removed: Old (FRAME 1:50)" in out
    assert "added: Fresh (FRAME 1:70, 4 layers inside)" in out
    assert "Was there" not in out and "Inner" not in out


def test_diff_page_without_snapshots(monkeypatch, capsys):
    page = {"ok": True, "value": {"fileKey": KEY, "file": "Draft", "page": {"id": "0:1", "name": "Page 1"},
                                  "top": []}}
    code, _, err, _ = cli(monkeypatch, capsys, "diff", "page", bridge_reply=page)
    assert code == 1 and "figaro snap" in err


def two_pages(**kw):
    """"Page 1" is open; "Flows" holds one frame, grown since its snapshot, and a new one."""
    other = {"id": "5:0", "name": "Flows", "type": "PAGE",
             "children": [layer("5:1", "Card", w=120), layer("5:2", "Fresh")]}
    return dict({"pages": [{"id": "0:1", "name": "Page 1", "type": "PAGE", "children": []}, other],
                 "fileKey": KEY}, **kw)


def on_two_pages():
    return FakeBridge(lambda payload: {"ok": True, "value": stub_run(payload["code"], two_pages())["r"]})


@needs_node
def test_diff_of_a_page_s_id_compares_that_page_while_another_is_open(monkeypatch, capsys):
    snapshots.save(KEY, [a_record("5:1", tree=node("5:1", "Card"), page={"id": "5:0", "name": "Flows"},
                                  pageTop=["5:1"])])
    code, out, _, calls = cli(monkeypatch, capsys, "diff", "5:0", "--json", bridge_reply=on_two_pages())
    assert code == 0 and len(calls) == 3  # one read more than `diff page`: the one that finds a page
    data = json.loads(out)
    assert data["page"] == {"id": "5:0", "name": "Flows"}
    [group] = data["snapped"]
    assert group["node"]["id"] == "5:1" and "size 100×40 → 120×40" in [c["text"] for c in group["layers"][0]["changes"]]
    assert [a["id"] for a in data["added"]] == ["5:2"]


@needs_node
def test_diff_of_a_page_s_id_without_snapshots_says_it_of_the_page(monkeypatch, capsys):
    code, out, err, calls = cli(monkeypatch, capsys, "diff", "5:0", bridge_reply=on_two_pages())
    assert code == 1 and not out and len(calls) == 2
    assert 'no snapshot of a top-level layer of page "Flows"' in err


@needs_node
def test_a_page_s_tree_is_not_read_and_its_list_loads_it():
    spec = two_pages(unloaded=["5:0"])  # its layers can't be reached before it is loaded
    value, _ = read(spec, "5:0", own=True)
    assert value["results"] == [{"id": "5:0", "name": "Flows", "type": "PAGE"}] and value["pageTops"] == {}
    listed, _ = run_script(snapshots.page_code("5:0"), spec)
    assert listed["page"] == {"id": "5:0", "name": "Flows"} and [t["id"] for t in listed["top"]] == ["5:1", "5:2"]


@pytest.mark.parametrize("layers, said", [
    ([None], "nothing compared"),
    ([None, []], "not all compared"),
])
def test_diff_page_with_a_frame_not_compared_does_not_say_no_changes(layers, said):
    since = {"taken": time.time(), "how": "snap", "by": None, "node": "1:1"}
    groups = [dict({"node": {"id": f"1:{i}", "name": "Home", "type": "FRAME"}, "since": since, "layers": got or []},
                   **({} if got is not None else {"note": "has over 20000 layers: not compared"}))
              for i, got in enumerate(layers)]
    out = snapshots.render_page({"page": {"id": "0:1", "name": "Page 1"}, "added": [], "snapped": groups})
    assert out[0].endswith(said) and "has over 20000 layers: not compared" in "\n".join(out)


# ─── done ────────────────────────────────────────────────────────────────

def done_reply(changed=("1:21",), removed=()):
    return {"ok": True, "file": "Draft", "text": "hi",
            "snap": {"fileKey": KEY, "changed": list(changed), "removed": list(removed)}}


def test_done_keeps_the_frames_the_agent_changed(monkeypatch, capsys):
    fake = FakeBridge(done_reply(), answer(result(), result("1:30")))
    code, out, err, calls = cli(monkeypatch, capsys, "done", "-A", "designer", bridge_reply=fake)
    assert code == 0
    assert 'kept how 2 frames look now: "figaro diff" shows what changes in them later' in err
    assert calls[1]["quick"] is True and calls[1]["probe"] is True and calls[1]["agent"] == "designer"
    assert calls[1]["target"] == KEY and calls[1]["timeout"] == snapshots.DONE_RUN
    assert '"frames": true' in calls[1]["code"] and '"maxRoots": 10' in calls[1]["code"]
    record, _ = snapshots.load(KEY, "1:10")
    assert (record["how"], record["by"]) == ("done", "designer")


def test_done_names_what_it_did_not_keep(monkeypatch, capsys):
    reply = answer(result(), {"id": "1:30", "name": "Big", "type": "FRAME", "over": True},
                   {"id": "1:31", "name": "Slow", "type": "FRAME", "late": True},
                   {"id": "1:32", "name": "Odd", "type": "FRAME", "error": "boom"}, more=2)
    code, _, err, _ = cli(monkeypatch, capsys, "done", bridge_reply=FakeBridge(done_reply(), reply))
    assert code == 0
    assert '"Big" 1:30 (over 2000 layers)' in err and '"Slow" 1:31 (out of time)' in err
    assert '"Odd" 1:32 (couldn\'t be read: boom)' in err
    assert "an older snapshot, if there is one, is from before these changes" in err
    assert "2 more frames (at most 10 a done)" in err


def test_done_says_that_not_everything_was_kept(monkeypatch, capsys):
    reply = done_reply()
    reply["snap"]["partial"] = True
    code, _, err, _ = cli(monkeypatch, capsys, "done", bridge_reply=FakeBridge(reply, answer(result())))
    [line] = [x for x in err.splitlines() if "kept" in x]  # one line says both
    assert code == 0 and "kept how 1 frame looks now" in line
    assert line.endswith('not everything you changed was kept for "figaro diff": figaro snap <frame> keeps one')
    # nothing named at all, as after a script that failed midway
    reply = done_reply(changed=())
    reply["snap"]["partial"] = True
    code, _, err, calls = cli(monkeypatch, capsys, "done", bridge_reply=reply)
    assert code == 0 and len(calls) == 1
    assert [x.strip() for x in err.splitlines() if "kept" in x] == [
        'not everything you changed was kept for "figaro diff": figaro snap <frame> keeps one']


def made_page():
    """A page with what one script made on it: "Small" (8 layers), "Mid" (1900), "Large" (2500,
    in a section)."""
    def frame(id, name, layers):
        return {"id": id, "name": name, "type": "FRAME",
                "children": [{"id": f"{id}.{n}", "name": "r", "type": "RECTANGLE"} for n in range(1, layers)]}

    large = {"id": "5:9", "name": "Flows", "type": "SECTION", "children": [frame("5:3", "Large", 2500)]}
    page = {"id": "5:0", "name": "Made", "type": "PAGE",
            "children": [frame("5:1", "Small", 8), frame("5:2", "Mid", 1900), large]}
    return {"pages": [{"id": "0:1", "name": "Page 1", "type": "PAGE", "children": []}, page], "fileKey": KEY}


def done_on_the_made_page(changed, pages):
    """after_done with the script it sends run on the stub: (the line, the frames it kept)."""
    def request(method, path, payload, timeout):
        return 200, {"ok": True, "value": stub_run(payload["code"], made_page())["r"]}

    snap = {"fileKey": KEY, "changed": changed, "removed": []}
    if pages is not None:
        snap["pages"] = pages
    lines = snapshots.after_done(snap, request)
    return "".join(lines), sorted(r["tree"]["name"] for r in snapshots.load_all(KEY)[0])


# the report of the build named the page, Small and its layers, Mid and some of Mid's
NAMED = ["5:0", "5:1"] + [f"5:1.{n}" for n in range(1, 8)] + ["5:2"] + [f"5:2.{n}" for n in range(1, 20)]


@needs_node
def test_done_reads_the_frames_of_a_made_page_that_the_report_did_not_name():
    line, kept = done_on_the_made_page(NAMED, {"5:0": True})
    assert kept == ["Mid", "Small"] and "kept how 2 frames look now" in line
    assert 'not kept: "Large" 5:3 (over 2000 layers)' in line and "figaro snap <frame> keeps one" in line


@needs_node
def test_done_reads_the_frames_of_a_copied_page():
    line, kept = done_on_the_made_page(["5:0"], {"5:0": True})  # the report names the page alone
    assert kept == ["Mid", "Small"] and '"Large" 5:3 (over 2000 layers)' in line


@needs_node
@pytest.mark.parametrize("changed, pages, frames", [
    # made, its report not cut, a named layer on it: that one's frame says enough
    (["5:0", "5:1"], {"5:0": False}, ["Small"]),
    # a page only renamed
    (["5:0"], None, []),
])
def test_done_leaves_the_rest_of_a_page_alone(changed, pages, frames):
    assert done_on_the_made_page(changed, pages)[1] == frames


def test_done_is_told_of_the_pages_an_agent_made():
    def item(id, op, type="FRAME"):
        return {"id": id, "op": op, "type": type}

    replies = {
        # a page with three frames: the report is cut short, the page is the only top one
        "build": {"created": 4411, "deleted": 0, "changed": 0, "more": 4381,
                  "top": [{"id": "5:0", "type": "PAGE"}],
                  "items": [item("5:0", "+", "PAGE")] + [item(f"5:1.{n}", "+") for n in range(29)]},
        "copy": {"created": 1, "deleted": 0, "changed": 0, "top": [{"id": "5:0", "type": "PAGE"}],
                 "items": [item("5:0", "+", "PAGE")]},
        "made": {"created": 2, "deleted": 0, "changed": 0, "top": [{"id": "5:0", "type": "PAGE"}],
                 "items": [item("5:0", "+", "PAGE"), item("5:1", "+")]},
        "renamed": {"created": 0, "deleted": 0, "changed": 1, "items": [item("0:1", "~", "PAGE")]},
    }

    async def go():
        c = await make_client()
        async with FakePlugin(c, name="Draft", key="KEY1", caps=OLD_CAPS + ("board",),
                              reply=lambda m: {"value": 1, "changes": replies[m["code"]]}, delay=0):
            got = {}
            for code in replies:
                await c.post("/exec", json={"code": code, "agent": "a"})
                got[code] = (await (await c.post("/done", json={"agent": "a"})).json())["snap"].get("pages")
            assert got == {"build": {"5:0": True}, "copy": {"5:0": True}, "made": {"5:0": False},
                           "renamed": None}
        await c.close()
    run(go())


def test_done_reads_again_the_snapshots_that_had_a_changed_or_removed_layer(monkeypatch, capsys):
    snapshots.save(KEY, [a_record(tree=node("1:10", "Card", kids=[node("1:21")])),
                           a_record("1:50", tree=node("1:50", "Old"))])
    reply = answer(result(), {"id": "1:50", "gone": True})
    fake = FakeBridge(done_reply(changed=(), removed=("1:21", "1:50")), reply)
    code, _, _, calls = cli(monkeypatch, capsys, "done", bridge_reply=fake)
    job = json.loads(calls[1]["code"].split("const job = ", 1)[1].split(";\n", 1)[0])
    assert code == 0 and sorted(job["also"]) == ["1:10", "1:50"]
    assert snapshots.load(KEY, "1:50") == (None, None)  # its frame is gone
    assert snapshots.load(KEY, "1:10")[0]


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "timed out waiting for the file"},
    {"ok": True, "value": "not the script's answer"},
])
def test_a_failing_snapshot_leaves_done_successful(monkeypatch, capsys, reply):
    fake = FakeBridge(done_reply(), reply)
    code, out, err, _ = cli(monkeypatch, capsys, "done", bridge_reply=fake)
    assert code == 0 and "shows you done" in out and "couldn't keep how the frames look now" in err


def test_an_older_bridge_names_no_frames(monkeypatch, capsys):
    code, out, err, calls = cli(monkeypatch, capsys, "done",
                                bridge_reply={"ok": True, "file": "Draft", "text": None})
    assert code == 0 and len(calls) == 1 and "kept how" not in err


def test_done_with_nothing_changed_reads_nothing(monkeypatch, capsys):
    code, _, err, calls = cli(monkeypatch, capsys, "done", bridge_reply=done_reply(changed=(), removed=()))
    assert code == 0 and len(calls) == 1 and "kept how" not in err


def test_done_raw_prints_only_the_reply_on_stdout(monkeypatch, capsys):
    fake = FakeBridge(done_reply(), answer(result()))
    code, out, err, calls = cli(monkeypatch, capsys, "done", "--raw", bridge_reply=fake)
    assert code == 0 and len(calls) == 2 and json.loads(out)["ok"] is True and "kept how" in err


# ─── what POST /done names ───────────────────────────────────────────────

def test_done_answers_with_the_layers_changed_since_the_last_one():
    def reply(code):
        items = [{"id": "1:21", "op": "~", "type": "TEXT", "name": "a", "props": ["characters"]},
                 {"id": "1:22", "op": "-", "type": "FRAME", "name": "b"},
                 {"id": "S:1,", "op": "~", "type": "STYLE", "name": "s"}]
        return {"text": "ok", "value": 1, "changes": {
            "created": 0, "deleted": 1, "changed": 1, "items": items, "top": []}}

    async def go():
        c = await make_client()
        async with FakePlugin(c, name="Draft", key="KEY1", caps=OLD_CAPS + ("board",), reply=reply):
            r = await c.post("/done", json={"agent": "a"})
            assert "snap" not in await r.json()  # nothing changed yet
            await c.post("/exec", json={"code": "x", "agent": "a"})
            got = await (await c.post("/done", json={"agent": "b"})).json()
            assert "snap" not in got  # another agent's changes
            got = await (await c.post("/done", json={"agent": "a"})).json()
            assert got["snap"] == {"fileKey": "KEY1", "changed": ["1:21"], "removed": ["1:22"]}
            assert "snap" not in await (await c.post("/done", json={"agent": "a"})).json()
            await c.post("/exec", json={"code": "x", "agent": "a", "read_only": True})
            assert "snap" not in await (await c.post("/done", json={"agent": "a"})).json()
        await c.close()
    run(go())


def test_done_is_told_when_a_report_did_not_name_everything():
    changes = {"created": 0, "deleted": 0, "changed": 1, "items": [{"id": "1:21", "op": "~", "type": "TEXT"}]}
    built = {"created": 40, "deleted": 0, "changed": 0, "more": 10, "top": [{"id": "2:1"}],
             "items": [{"id": f"2:{i}", "op": "+", "type": "FRAME"} for i in range(30)]}
    replies = {
        "cut": {"value": 1, "changes": dict(changes, changed=5, more=4)},
        "cut removed": {"value": 1, "changes": dict(built, deleted=1, more=11)},
        "cut top": {"value": 1, "changes": dict(changes, topMore=1)},
        # nothing lost: what was cut is inside the new layers the report names
        "build": {"value": 1, "changes": built},
        "build and edit": {"value": 1, "changes": dict(built, changed=1, items=changes["items"] + built["items"])},
        "failed": {"type": "error", "text": "boom", "changes": changes},
        "failed early": {"type": "error", "text": "boom"},
        "whole": {"value": 1, "changes": changes},
    }

    async def go():
        c = await make_client()
        async with FakePlugin(c, name="Draft", key="KEY1", caps=OLD_CAPS + ("board",),
                              reply=lambda m: replies.get(m["code"], {"value": 1}), delay=0) as p:
            async def done(code, **body):
                await c.post("/exec", json=dict({"code": code, "agent": "a"}, **body))
                return (await (await c.post("/done", json={"agent": "a"})).json()).get("snap")

            for code in ("cut", "cut removed", "cut top", "failed"):
                assert (await done(code))["partial"] is True, code
                assert "snap" not in await (await c.post("/done", json={"agent": "a"})).json()  # told once
            assert await done("failed early") is None
            for code in ("whole", "build", "build and edit"):
                assert "partial" not in await done(code), code
            assert await done("cut", read_only=True) is None
            p.delay = 1.3  # longer than the script's time and the bridge's grace after it
            assert (await done("slow", timeout=0.1))["partial"] is True
        await c.close()
    run(go())
