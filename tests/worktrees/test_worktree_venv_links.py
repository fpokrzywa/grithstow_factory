"""S0-4 review finding 5: a virtual environment's links to its interpreter never block finish.

A .venv made by `python -m venv` (symlinks on POSIX, launcher files on Windows), by
`uv venv`, and by hand (a symlink to the interpreter on POSIX, a copied launcher on
Windows) is removed with the worktree, and the interpreter it pointed at survives
byte for byte.

Everything is created under tmp_path, offline, with uv's cache there too.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from worktree_guard import Guard, assert_finished_or_whole, base_python, finish_bounded
from worktree_support import Env

KINDS = ["python -m venv", "uv venv", "by hand"]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("kind", KINDS)
def test_a_venv_pointing_at_an_interpreter_outside_is_removed_and_the_interpreter_survives(
    env: Env, tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_CACHE_DIR", (tmp_path / "uv-cache").as_posix())
    interpreter = base_python()
    before = (digest(interpreter), interpreter.stat().st_size)
    wt = env.start()
    guard = Guard.make(env)
    venv = wt.path / ".venv"
    if kind == "python -m venv":
        subprocess.run(
            [str(interpreter), "-I", "-m", "venv", "--without-pip", str(venv)],
            check=True,
            capture_output=True,
            timeout=120,
        )
    elif kind == "uv venv":
        subprocess.run(
            [
                "uv",
                "venv",
                "--offline",
                "--no-python-downloads",
                "--python",
                str(interpreter),
                str(venv),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
    else:
        scripts = venv / ("Scripts" if os.name == "nt" else "bin")
        scripts.mkdir(parents=True)
        if os.name == "nt":
            shutil.copy2(interpreter, scripts / "python.exe")
        else:
            os.symlink(interpreter, scripts / "python")
    assert venv.is_dir()

    outcome = finish_bounded(env, wt)

    assert outcome is None, f"finish refused a {kind} environment: {outcome}"
    assert_finished_or_whole(env, wt, outcome)
    assert (digest(interpreter), interpreter.stat().st_size) == before
    assert interpreter.parent.is_dir()
    guard.check(removed=wt.path)
