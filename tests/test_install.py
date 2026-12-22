"""tools/install.sh and the skill it links.

install.sh runs here against temporary folders (--bin, --skills, or HOME set to
one), never against ~/.local/bin, ~/.claude/skills or ~/.agents/skills. It runs
from a copy of the checkout whose venv is this Python: in the checkout itself it
would make ./venv where there is none, and start-bridge.sh, run by another test
at the same time, takes a half-made one.

    pytest tests/test_install.py
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import figaro

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skill" / "figaro"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="install.sh is for macOS / Linux")


@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    repo = tmp_path_factory.mktemp("checkout")
    for folder in ("tools", "skill"):
        shutil.copytree(ROOT / folder, repo / folder)
    for module in ROOT.glob("*.py"):
        shutil.copy(module, repo)
    python = repo / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    return repo


@pytest.fixture
def run(checkout):
    def run(*args, env=None):
        return subprocess.run(["bash", str(checkout / "tools" / "install.sh"), *map(str, args)], env=env,
                              capture_output=True, text=True, timeout=120)
    return run


@pytest.fixture
def install(run, tmp_path):
    def install(*extra):
        bin_dir, skills = tmp_path / "bin", tmp_path / "skills"
        r = run("--bin", bin_dir, "--skills", skills, *extra)
        return r, bin_dir / "figaro", skills / "figaro"
    return install


def test_installs_a_command_that_runs_from_any_folder(install, checkout, tmp_path):
    r, cmd, link = install()
    assert r.returncode == 0, r.stderr
    assert os.access(cmd, os.X_OK)
    assert str(checkout / "venv" / "bin" / "python") in cmd.read_text()
    run = subprocess.run([str(cmd), "--help"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0 and "inspect" in run.stdout
    assert link.is_symlink() and link.resolve() == checkout / "skill" / "figaro"
    assert (link / "SKILL.md").exists()


def test_running_it_again_changes_nothing(install):
    _, cmd, _ = install()
    before = cmd.read_text()
    r, cmd, _ = install()
    assert r.returncode == 0, r.stderr
    assert "already there" in r.stdout and cmd.read_text() == before


def test_a_stale_command_of_ours_is_rewritten(install):
    _, cmd, _ = install()
    cmd.write_text(cmd.read_text().replace("figaro.py", "old.py"))
    r, cmd, _ = install()
    assert r.returncode == 0 and "figaro.py" in cmd.read_text() and "old.py" not in cmd.read_text()


def test_never_overwrites_what_is_not_ours(install, tmp_path):
    (tmp_path / "bin").mkdir()
    foreign = tmp_path / "bin" / "figaro"
    foreign.write_text("#!/bin/sh\necho someone else\n")
    r, _, link = install()
    assert r.returncode == 1 and "not ours" in r.stderr
    assert foreign.read_text() == "#!/bin/sh\necho someone else\n"

    foreign.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    link.mkdir()
    r, _, _ = install()
    assert r.returncode == 1 and "not a link" in r.stderr and link.is_dir() and not link.is_symlink()


def test_uninstall_removes_only_ours(install):
    install()
    r, cmd, link = install("--uninstall")
    assert r.returncode == 0 and not cmd.exists() and not link.is_symlink()

    cmd.write_text("mine")
    r, cmd, _ = install("--uninstall")
    assert "not ours" in r.stdout and cmd.read_text() == "mine"


def test_by_default_the_skill_goes_where_claude_code_and_other_agents_look(run, checkout, tmp_path):
    env = {**os.environ, "HOME": str(tmp_path)}
    links = [tmp_path / ".claude" / "skills" / "figaro", tmp_path / ".agents" / "skills" / "figaro"]
    r = run(env=env)
    assert r.returncode == 0, r.stderr
    assert os.access(tmp_path / ".local" / "bin" / "figaro", os.X_OK)
    assert all(link.is_symlink() and link.resolve() == checkout / "skill" / "figaro" for link in links)

    r = run("--uninstall", env=env)
    assert r.returncode == 0 and not any(link.is_symlink() for link in links)
    assert not (tmp_path / ".local" / "bin" / "figaro").exists()


def test_every_skills_folder_gets_a_link_even_when_one_is_taken(run, checkout, tmp_path):
    taken, free = tmp_path / "taken", tmp_path / "free"
    (taken / "figaro").mkdir(parents=True)
    r = run("--bin", tmp_path / "bin", "--skills", taken, "--skills", free)
    assert r.returncode == 1 and "not a link" in r.stderr
    assert (taken / "figaro").is_dir() and not (taken / "figaro").is_symlink()
    assert (free / "figaro").is_symlink() and (free / "figaro").resolve() == checkout / "skill" / "figaro"


# ─── the skill ────────────────────────────────────────────────────────────

def frontmatter():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "SKILL.md starts with a --- frontmatter block"
    head = m.group(1)
    name = re.search(r"^name: (.+)$", head, re.M).group(1).strip()
    desc = re.search(r"^description: >-\n((?:  .*\n?)+)", head + "\n", re.M).group(1)
    return name, " ".join(line.strip() for line in desc.splitlines()), text


def test_skill_frontmatter():
    name, desc, _ = frontmatter()
    assert name == "figaro" == SKILL.name
    assert 0 < len(desc) <= 1024, len(desc)


def test_skill_names_every_command_and_reference():
    _, _, text = frontmatter()
    every = text + "".join(p.read_text(encoding="utf-8") for p in (SKILL / "references").glob("*.md"))
    for cmd in set(figaro.DISPATCH) - {"import-component"}:  # icomp is its short name
        assert f"figaro {cmd}" in every or f"`{cmd}`" in every, cmd
    for ref in re.findall(r"`references/([\w-]+\.md)`", text):
        assert (SKILL / "references" / ref).exists(), ref
