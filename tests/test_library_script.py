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
// {hang: [kinds], refuse: [kinds], page: "full" | "empty" | "hidden" | "stuck"}
const spec = JSON.parse(specText);
const never = () => new Promise(() => {});
const asked = {};
const answer = (kind, value) => (key) => {
  asked[kind] = key === undefined ? true : key;
  // Figma refuses a key with a plain string, not an Error
  if (spec.refuse.includes(kind)) return Promise.reject("Could not find a published component with the key k");
  return spec.hang.includes(kind) ? never() : Promise.resolve(value);
};
const comp = (key, name, parent) => ({ key, name, remote: true, parent: parent || null });
const inst = (main, children) => ({ type: "INSTANCE", children: children || [], getMainComponentAsync: async () => main });
const styled = { type: "RECTANGLE", fillStyleId: "S:1", boundVariables: { fills: [{ type: "VARIABLE_ALIAS", id: "V:1" }] } };
const nested = inst(comp("NESTED", "Base"));
const PAGES = {
  full: [{ type: "FRAME", children: [inst(comp("TOP", "Button"), [nested]), styled] }],
  empty: [{ type: "FRAME", children: [{ type: "RECTANGLE", fillStyleId: "", boundVariables: {} }] }],
  // what may be unpublished: the names Figma keeps out of a library, and a component nested in an instance
  hidden: [inst(comp("DOT", ".Base"), [nested]), inst(comp("V", "Size=M", { type: "COMPONENT_SET", name: "_Part" })),
    { type: "RECTANGLE", fillStyleId: "S:hidden", boundVariables: { fills: [{ type: "VARIABLE_ALIAS", id: "V:hidden" }] } }],
  stuck: [{ type: "INSTANCE", children: [], getMainComponentAsync: never }, styled],
};
const figma = {
  currentPage: { children: PAGES[spec.page] },
  teamLibrary: { getAvailableLibraryVariableCollectionsAsync: answer("list", []) },
  getStyleByIdAsync: async (id) => ({ key: "STYLE", remote: true, name: id === "S:hidden" ? "_private" : "Text/Body" }),
  importComponentByKeyAsync: answer("component", {}),
  importStyleByKeyAsync: answer("style", {}),
  variables: {
    getVariableByIdAsync: async (id) => ({ key: "VAR", remote: true, name: "color/brand",
      hiddenFromPublishing: id === "V:hidden" }),
    importVariableByKeyAsync: answer("variable", {}),
  },
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const t0 = Date.now();
new AsyncFunction("figma", code)(figma).then((value) => {
  console.log(JSON.stringify({ value, asked, ms: Date.now() - t0 }));
  process.exit(0);  // the imports that hang would keep it running
});
"""


def run(page="full", hang=(), wait_ms=900, refuse=()):
    spec = json.dumps({"page": page, "hang": list(hang), "refuse": list(refuse)})
    out = subprocess.run(["node", "-e", RUNNER, figaro._library_script(wait_ms), spec],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def hung(got):
    return sorted(k for k, v in got["value"].items() if v and v.get("hung"))


def test_one_of_each_kind_is_imported():
    got = run()
    assert got["asked"] == {"list": True, "component": "TOP", "style": "STYLE", "variable": "VAR"}
    assert hung(got) == []
    assert all("ms" in got["value"][k] for k in ("list", "component", "style", "variable"))


def test_what_hangs_is_told_from_what_answers():
    got = run(hang=["component"])
    assert hung(got) == ["component"]
    assert all("ms" in got["value"][k] for k in ("list", "style", "variable"))


def test_a_key_figma_refuses_is_an_answer():
    got = run(refuse=["component"])
    assert hung(got) == []
    assert got["value"]["component"]["error"] == "Could not find a published component with the key k"


def test_all_of_them_wait_at_once_and_not_one_after_another():
    got = run(hang=["list", "component", "style", "variable"], wait_ms=1500)
    assert hung(got) == ["component", "list", "style", "variable"]
    assert got["ms"] < 4 * 1500


def test_a_page_with_nothing_from_a_library_tries_no_import():
    got = run(page="empty")
    assert got["asked"] == {"list": True}
    assert [got["value"][k] for k in ("component", "style", "variable")] == [None, None, None]


def test_what_may_be_unpublished_is_not_tried():
    assert run(page="hidden")["asked"] == {"list": True}


def test_a_look_that_hangs_ends_and_the_list_still_answers():
    got = run(page="stuck")
    assert "ms" in got["value"]["list"] and got["value"]["component"] is None
