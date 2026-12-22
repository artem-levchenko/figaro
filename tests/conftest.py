"""Shared test setup: every test, in every file, starts with a clean bridge.

The bridge keeps its state in module globals. Without this reset a test that
pins the Host check, or leaves a plugin registered, leaks into the next test
file — the fixture used to live in test_bridge.py only.
"""
import os
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient

# Bridges the tests start (some run the real start-bridge.sh) never ask GitHub
# for releases.
os.environ["FIGARO_NO_UPDATE_CHECK"] = "1"
# start-bridge.sh runs the checkout's venv, else this, else whatever python3 is,
# which may lack aiohttp: in a checkout with no venv it is the tests' own Python.
os.environ.setdefault("FIGARO_PYTHON", sys.executable)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge  # noqa: E402
import bridge_board  # noqa: E402
import bridge_comments  # noqa: E402
import bridge_exec  # noqa: E402
import bridge_review  # noqa: E402
import bridge_settings  # noqa: E402
import bridge_update  # noqa: E402
import cli_extras  # noqa: E402
import figaro  # noqa: E402
import snapshots  # noqa: E402


TEST_TOKEN = "test-token"
# What a plugin window in Figma's desktop app sends (checked live): the bridge
# takes a socket with Origin "null" only from Figma's app (bridge.FIGMA_APP).
# Every test client sends it, so the tests' stand-ins for the plugin pass.
FIGMA_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Figma/126.9.11 Chrome/150.0.7871.250 Electron/43.7.7 Safari/537.36 FigmaARM")


def pytest_configure(config):
    # pytest-xdist's own mark, named here too so that a run without it knows it
    config.addinivalue_line("markers", "xdist_group(name): one worker takes these (--dist loadgroup)")


@pytest.fixture(autouse=True)
def clean_state(tmp_path, tmp_path_factory, monkeypatch):
    # The bridge wants its token on every request that changes something: every
    # test client sends it, unless a test removes it (tests/test_token.py).
    monkeypatch.setattr(bridge, "TOKEN", TEST_TOKEN)
    # figaro.main() keeps its flags in the module: what a test ran with (-T, -A)
    # must not reach the next one. Which one that is depends on the files run
    # and, in a parallel run, on the worker.
    for name, value in (("HOST", figaro.DEFAULT_HOST), ("PORT", figaro.DEFAULT_PORT), ("TARGET", None),
                        ("PARALLEL", False), ("AGENT", None), ("QUEUE_TIMEOUT", None), ("READ_ONLY", False),
                        ("CHECKPOINT", None), ("NOTICE_ALWAYS", False), ("IMPORT_TIMEOUT", None)):
        monkeypatch.setattr(figaro, name, value)
    # The CLI's token file: never the real ~/.figaro.
    token_file = tmp_path_factory.mktemp("figaro-home") / "token"
    token_file.write_text(TEST_TOKEN)
    monkeypatch.setenv("FIGARO_TOKEN_FILE", str(token_file))
    orig_init = TestClient.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault("headers", {"X-Figaro-Token": TEST_TOKEN, "User-Agent": FIGMA_UA})
        orig_init(self, *args, **kwargs)
    monkeypatch.setattr(TestClient, "__init__", init)
    # Checkpoint times are kept in ~/.cache/figaro — never touch the real one.
    monkeypatch.setattr(bridge_exec, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(bridge_exec, "CHECKPOINTS_FILE", tmp_path / "state" / "checkpoints.json")
    # Nor the snapshots `done` keeps, in this process or a CLI it starts.
    monkeypatch.setenv("FIGARO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(snapshots, "STATE_DIR", tmp_path / "state")

    def reset():
        for registry in (bridge.PENDING, bridge.PLUGINS, bridge.LOCKS, bridge.ABANDONED, bridge.ENDED,
                         bridge.QUEUE, bridge_exec.CHECKPOINTS, bridge_board.FILES,
                         bridge_board.LOST, bridge_update.FAILED, bridge_settings.SETTINGS,
                         bridge_settings.NOTES):
            registry.clear()
        bridge_comments.reset()
        bridge_review.reset()
        bridge.CHECKED = 0.0
        bridge.ALLOWED_HOSTS = set()
        bridge.UPDATE = None
        bridge.SKIPPED = None
        cli_extras._verdicts.clear()  # what the CLI found on a port is kept for one process
        bridge_exec._loaded = False
        bridge_board._send_task = None
        bridge_update.STATE.update(step=None, what=None, to=None)
        bridge_update.RESTART.update(argv=None, port=8788)
    reset()
    yield
    reset()
