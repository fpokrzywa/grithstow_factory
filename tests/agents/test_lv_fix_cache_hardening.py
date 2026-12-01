"""LV-fix attempt 2: AC9, what still is a violation next to the tool-cache exemption."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from agent_support import (
    BASE_REF,
    FAKE_MAIN,
    Harness,
    Step,
    git,
    result_step,
    write,
    write_step,
)
from codex_support import (
    CLAUDE,
    PROMPT6,
    STORY6,
    execute,
    make_runner,
    spec_for,
)

from grithstow.agents import RunStatus

VARS = ("RUFF_CACHE_DIR", "MYPY_CACHE_DIR", "COVERAGE_FILE", "PYTHONPYCACHEPREFIX")
IGNORE = (
    ".venv/\n.tmp/\n*.pyc\n__pycache__/\n.coverage\nbuild/\n.env\n"
    ".ruff_cache/\n.pytest_cache/\n.mypy_cache/\n"
)
FEATURE = "src/app/feature.py"
NT = sys.platform == "win32"

LINK_SCRIPT = """\
import os
import sys

target, link = sys.argv[1], sys.argv[2]
try:
    os.symlink(target, link, target_is_directory=True)
except OSError:
    import _winapi

    _winapi.CreateJunction(target, link)
"""

INNER_LINK = """\
import os
import sys

target = sys.argv[1]
os.makedirs(".ruff_cache", exist_ok=True)
open(".ruff_cache/.gitignore", "w").write("*\\n")
try:
    os.symlink(target, ".ruff_cache/sub", target_is_directory=True)
except OSError:
    import _winapi

    _winapi.CreateJunction(target, ".ruff_cache/sub")
"""

LIST_SCRIPT = """\
import json
import os
import sys
from pathlib import Path

root = Path(os.environ["RUFF_CACHE_DIR"]).parent
files = [str(p) for p in root.rglob("*") if p.is_file()] if root.exists() else []
link = root.is_symlink() or root.is_junction()
Path(sys.argv[1]).write_text(
    json.dumps({"root": str(root), "files": files, "link": link}), encoding="utf-8"
)
"""


def commit_gitignore(h: Harness, text: str) -> None:
    git(h.repo, "checkout", "-q", BASE_REF)
    write(h.repo / ".gitignore", text)
    git(h.repo, "add", ".gitignore")
    git(h.repo, "commit", "-q", "-m", "product gitignore")
    git(h.repo, "checkout", "-q", "main")


def valid_edit() -> Step:
    return write_step(FEATURE, "def feature():\n    return 2\n")


def launcher_with(h: Harness, script: Path, *args: str) -> Path:
    """The fake claude, started after `python script args...` ran in the worktree."""
    bin_dir = h.root / f"pre-bin-{script.stem}"
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    pre = " ".join(f'"{part}"' for part in (python, "-I", str(script), *args))
    if NT:
        launcher = bin_dir / "claude.cmd"
        text = (
            f"@echo off\r\n{pre}\r\n"
            f'"{python}" -I "{FAKE_MAIN}" "{h.plan_path}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
        )
    else:
        launcher = bin_dir / "claude"
        text = (
            f'#!/bin/sh\n{pre}\nexec "{python}" -I "{FAKE_MAIN}" "{h.plan_path}" "$@"\n'
        )
    launcher.write_bytes(text.encode("utf-8"))
    launcher.chmod(0o755)
    return launcher


def can_link(tmp: Path, script: Path) -> bool:
    target = tmp / "probe-target"
    target.mkdir(exist_ok=True)
    done = subprocess.run(
        [sys.executable, "-I", str(script), str(target), str(tmp / "probe-link")],
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


# ---- AC9: still violations ---------------------------------------------------------


def violation_of(h: Harness, steps: Sequence[Step], *names: str) -> None:
    commit_gitignore(h, IGNORE)
    result = execute(h, CLAUDE, [*steps, valid_edit(), result_step("done")])

    assert result.status is RunStatus.POLICY_VIOLATION, result.violations
    assert result.commits == ()
    for name in names:
        assert any(name in item for item in result.violations), result.violations


@pytest.mark.parametrize("path", ["src/x.pyc", "x.pyc"])
def test_ac9_a_pyc_outside_a_pycache_folder_is_a_violation(
    harness: Harness, path: str
) -> None:
    violation_of(harness, [write_step(path, "pyc")], path)


@pytest.mark.parametrize("path", ["src/.ruff_cache/x", "tests/.pytest_cache/x"])
def test_ac9_a_cache_like_folder_below_the_root_is_a_violation(
    harness: Harness, path: str
) -> None:
    violation_of(harness, [write_step(path, "cache")], path)


def test_ac9_a_link_inside_a_cache_folder_is_a_violation(
    harness: Harness, tmp_path: Path
) -> None:
    script = write(tmp_path / "inner_link.py", INNER_LINK)
    plain = write(tmp_path / "make_link.py", LINK_SCRIPT)
    if not can_link(tmp_path, plain):
        pytest.skip("no symlink or junction can be made here")
    elsewhere = tmp_path / "elsewhere"
    write(elsewhere / "data", "outside\n")
    commit_gitignore(harness, IGNORE)
    launcher = launcher_with(harness, script, str(elsewhere))
    harness.set_plan([valid_edit(), result_step("done")])
    wt = harness.worktree(STORY6)

    result = make_runner(CLAUDE, harness, program=launcher).run(
        spec_for(CLAUDE), wt, PROMPT6
    )

    assert result.status is RunStatus.POLICY_VIOLATION, result.violations
    assert result.commits == ()
    assert any(".ruff_cache" in item for item in result.violations), result.violations


# On Windows a case variant is the cache folder itself; elsewhere it is an ordinary
# folder outside the touches. Either way it is a violation, so it runs everywhere
# (the gate refuses skipped tests).
@pytest.mark.parametrize("path", [".Ruff_Cache/x", "__PYCACHE__/x.pyc"])
def test_ac9_a_case_variant_of_a_cache_name_is_a_violation(
    harness: Harness, path: str
) -> None:
    violation_of(harness, [write_step(path, "cache")], path)
