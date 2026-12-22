"""The script `figaro doctor` runs in the file to try the library's imports
(figaro._library_script), run by node on a stub of Figma: a page with an
instance of a library component, a layer with a library style and one bound to
a library variable.

    pytest tests/test_library_script.py
"""
import json
import shutil
import subprocess

import pytest

import figaro

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

RUNNER = r"""
const [code, specText] = process.argv.slice(1);
// {hang, refuse: [kinds or keys], slow: ms each answer takes, page}
const spec = JSON.parse(specText);
const never = () => new Promise(() => {});
const asked = {};
const answer = (kind) => (key) => {
  if (kind === "list") key = "list";
  (asked[kind] = asked[kind] || []).push(key);
  // Figma refuses a key with a plain string, not an Error
  if (spec.refuse.includes(kind)) return Promise.reject("Could not find a published component with the key k");
  if (spec.hang.includes(kind) || spec.hang.includes(key)) return never();
  return new Promise((r) => setTimeout(() => r({}), spec.slow));
};
const comp = (key, set) => ({ key, name: key, remote: true,
  parent: set ? { type: "COMPONENT_SET", key: set, name: set } : null });
const inst = (main, children) => ({ type: "INSTANCE", children: children || [], getMainComponentAsync: async () => main });
const styled = (id) => ({ type: "RECTANGLE", fillStyleId: "S:" + id });
const bound = (id) => ({ type: "RECTANGLE", boundVariables: { fills: [{ type: "VARIABLE_ALIAS", id: "V:" + id }] } });
const frame = (...children) => ({ type: "FRAME", children });
const PAGES = {
  full: [frame(inst(comp("TOP"), [inst(comp("NESTED"))]), styled("STYLE"), bound("VAR"))],
  empty: [frame({ type: "RECTANGLE", fillStyleId: "", boundVariables: {} })],
  // what may be unpublished: the names Figma keeps out of a library, and a component nested in an instance
  hidden: [inst(comp(".Base"), [inst(comp("NESTED"))]), inst(comp("V", "_Part")), styled("_private"), bound("hidden")],
  // an instance pasted from a library this file doesn't have comes first
  pasted: [inst(comp("GONE")), inst(comp("GOOD"))],
  // a card whose own layers use a foundation library that isn't enabled; nothing else does
  inside: [inst(comp("GOOD"), [styled("GONE-S"), bound("GONE-V")])],
  // more than three of each, two variants of one set, two variables of one collection, and some inside instances
  many: [inst(comp("A1", "A"), [styled("IN"), bound("in:IN")]), inst(comp("A2", "A")), inst(comp("B")), inst(comp("C")),
    inst(comp("D")), styled("s1"), styled("s1"), styled("s2"), styled("s3"), styled("s4"),
    bound("x:v1"), bound("x:v2"), bound("y:v3"), bound("z:v4")],
  stuck: [{ type: "INSTANCE", children: [], getMainComponentAsync: never }, styled("STYLE")],
};
const figma = {
  currentPage: { children: PAGES[spec.page] },
  teamLibrary: { getAvailableLibraryVariableCollectionsAsync: answer("list") },
  getStyleByIdAsync: async (id) => ({ key: id.slice(2), remote: true, name: id.slice(2) }),
  importComponentByKeyAsync: answer("component"),
  importStyleByKeyAsync: answer("style"),
  variables: {
    getVariableByIdAsync: async (id) => {
      const [collection, key] = id.slice(2).includes(":") ? id.slice(2).split(":") : ["c", id.slice(2)];
      return { key, remote: true, name: key, variableCollectionId: collection, hiddenFromPublishing: key === "hidden" };
    },
    importVariableByKeyAsync: answer("variable"),
  },
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction("figma", code)(figma).then((value) => {
  console.log(JSON.stringify({ value, asked }));
  process.exit(0);  // the imports that hang would keep it running
});
"""


def run(page="full", hang=(), wait_ms=900, refuse=(), slow=0):
    spec = json.dumps({"page": page, "hang": list(hang), "refuse": list(refuse), "slow": slow})
    out = subprocess.run(["node", "-e", RUNNER, figaro._library_script(wait_ms), spec],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def said(got):
    """Per kind: what each of its samples said, "hung" or "ok"."""
    value = dict(got["value"])
    value["list"] = [value["list"]]
    return {k: ["hung" if x.get("hung") else "ok" for x in v] for k, v in value.items()}


def test_one_of_each_kind_is_imported_when_that_is_all_there_is():
    got = run()
    assert got["asked"] == {"list": ["list"], "component": ["TOP"], "style": ["STYLE"], "variable": ["VAR"]}
    assert said(got) == {"list": ["ok"], "component": ["ok"], "style": ["ok"], "variable": ["ok"]}


def test_up_to_three_of_each_kind_different_ones_and_outside_instances_first():
    asked = run(page="many")["asked"]
    assert asked["component"] == ["A1", "B", "C"]  # one of a set
    assert asked["style"] == ["s1", "s2", "s3"]  # none from inside an instance
    assert asked["variable"] == ["v1", "v3", "v4"]  # a collection each


def test_a_component_from_a_library_the_file_lacks_does_not_speak_for_the_rest():
    got = run(page="pasted", hang=["GONE"])
    assert said(got)["component"] == ["hung", "ok"]


def test_styles_and_variables_are_taken_inside_instances_when_nothing_else_has_one():
    got = run(page="inside", hang=["GONE-S", "GONE-V"])
    assert got["asked"]["style"] == ["GONE-S"] and got["asked"]["variable"] == ["GONE-V"]
    assert said(got)["style"] == said(got)["variable"] == ["hung"]


def test_what_hangs_is_told_from_what_answers():
    got = run(hang=["component"])
    assert said(got) == {"list": ["ok"], "component": ["hung"], "style": ["ok"], "variable": ["ok"]}
    assert got["value"]["component"][0]["ms"] >= 500  # the time it really had


def test_a_key_figma_refuses_is_an_answer():
    got = run(refuse=["component"])
    assert said(got)["component"] == ["ok"]
    assert got["value"]["component"][0]["error"] == "Could not find a published component with the key k"


def test_all_of_them_wait_at_once_and_not_one_after_another():
    # every answer takes 0.6 of the script's time: two waited for one after another would not fit
    got = run(page="many", wait_ms=3000, slow=1800)
    assert said(got) == {"list": ["ok"], "component": ["ok"] * 3, "style": ["ok"] * 3, "variable": ["ok"] * 3}


def test_a_page_with_nothing_from_a_library_tries_no_import():
    got = run(page="empty")
    assert got["asked"] == {"list": ["list"]}
    assert [got["value"][k] for k in ("component", "style", "variable")] == [[], [], []]


def test_what_may_be_unpublished_is_not_tried():
    assert run(page="hidden")["asked"] == {"list": ["list"]}


def test_a_look_that_hangs_ends_and_the_list_still_answers():
    got = run(page="stuck")
    assert "ms" in got["value"]["list"] and got["value"]["component"] == []
