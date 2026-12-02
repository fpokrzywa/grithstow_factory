"""S0-4 review finding 2: a worktree that is in use is never half-removed.

Windows: a running program from the worktree, a library loaded from it, and a process
whose current folder is inside it each make finish fail after its retries with
WorktreeError, with the folder whole, registered and usable (start returns the same
worktree); once the process ends, finish succeeds. POSIX: finish succeeds or refuses,
never half-removed. A file opened by another thread right after finish starts is
either waited for or refused, with everything whole.

Every process is started with its working folder in tmp_path (or, for the current-folder
cases, inside the test's own worktree) and is killed in a finally block.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path

import pytest
from worktree_guard import (
    DEADLINE,
    FinishRun,
    Guard,
    assert_finished_or_whole,
    base_python,
    is_windows,
    stop_process,
)
from worktree_support import Env, write

from grithstow.worktrees import Worktree

KINDS = ["running program", "loaded library", "current folder", "worktree root cwd"]

_IDLE = "import sys; sys.stdin.read()"
_LOAD = (
    "import ctypes, pathlib, sys\n"
    "loader = getattr(ctypes, 'WinDLL', ctypes.CDLL)\n"
    "loader(sys.argv[1])\n"
    "pathlib.Path(sys.argv[2]).write_text('loaded')\n"
    "sys.stdin.read()\n"
)


def _library() -> Path:
    if is_windows():
        return Path(sys.base_prefix) / "DLLs" / "unicodedata.pyd"
    found = sorted((Path(sysconfig.get_path("stdlib")) / "lib-dynload").glob("*.so"))
    assert found, "no extension module to load"
    return found[0]


def occupy(kind: str, wt: Worktree, tmp_path: Path) -> subprocess.Popen[bytes]:
    """Start a process that keeps the worktree in use. The caller stops it in a finally."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    pipe, null = subprocess.PIPE, subprocess.DEVNULL
    if kind == "running program":
        scripts = wt.path / ".venv" / ("Scripts" if is_windows() else "bin")
        scripts.mkdir(parents=True)
        if is_windows():
            # Antivirus kills a renamed cmd.exe, so a plain program (loopback ping) is used.
            source = Path(os.environ["SYSTEMROOT"]) / "System32" / "PING.EXE"
            exe, args = scripts / "tool.exe", ["-n", "120", "127.0.0.1"]
        else:
            found = shutil.which("sleep")
            assert found, "no sleep program to copy"
            source, exe, args = Path(found), scripts / "tool", ["60"]
        shutil.copy2(source, exe)
        proc = subprocess.Popen(
            [str(exe), *args], cwd=elsewhere, stdin=pipe, stdout=null, stderr=null
        )
        return proc
    if kind == "loaded library":
        lib_dir = wt.path / ".venv" / "Lib"
        lib_dir.mkdir(parents=True)
        library = lib_dir / _library().name
        shutil.copy2(_library(), library)
        ready = tmp_path / "ready.txt"
        proc = subprocess.Popen(
            [str(base_python()), "-I", "-c", _LOAD, str(library), str(ready)],
            cwd=elsewhere,
            stdin=pipe,
            stdout=null,
            stderr=null,
        )
        try:
            deadline = time.monotonic() + DEADLINE
            while not ready.exists():
                assert proc.poll() is None, "the loader process ended early"
                assert time.monotonic() < deadline, "the library was not loaded"
                time.sleep(0.05)
        except BaseException:
            stop_process(proc)
            raise
        return proc
    cwd = wt.path
    if kind == "current folder":
        cwd = wt.path / ".tmp" / "cwd"
        cwd.mkdir(parents=True)
    return subprocess.Popen(
        [str(base_python()), "-I", "-c", _IDLE],
        cwd=cwd,
        stdin=pipe,
        stdout=null,
        stderr=null,
    )


@pytest.mark.parametrize("kind", KINDS)
def test_finish_fails_while_the_worktree_is_in_use_and_succeeds_after(
    env: Env, tmp_path: Path, kind: str
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    syncs = len(env.sync.calls)
    proc = occupy(kind, wt, tmp_path)
    try:
        time.sleep(0.4)
        assert proc.poll() is None, "the helper process ended before finish ran"
        began = time.monotonic()
        outcome = FinishRun(env, wt).start().result(DEADLINE - 1)
        elapsed = time.monotonic() - began
        if is_windows():
            assert outcome is not None, f"finish removed a worktree with a {kind}"
        assert_finished_or_whole(env, wt, outcome)
        guard.check(removed=wt.path if outcome is None else None)
        if is_windows():
            assert elapsed >= 1.0, f"finish did not retry before it gave up ({outcome})"
        assert len(env.sync.calls) == syncs, "a refusal must not prepare it again"
    finally:
        stop_process(proc)

    if outcome is not None:
        assert FinishRun(env, wt).start().result(DEADLINE - 1) is None
        assert_finished_or_whole(env, wt, None)
        guard.check(removed=wt.path)


@pytest.mark.parametrize("delay", [0.0, 0.1, 0.3])
def test_a_file_opened_right_after_finish_starts_is_waited_for_or_refused(
    env: Env, delay: float
) -> None:
    wt = env.start()
    target = write(wt.path / ".tmp" / "late" / "data.bin", "late\n")
    guard = Guard.make(env)
    go = threading.Event()

    def opener() -> None:
        go.wait()
        time.sleep(delay)
        try:
            with target.open("rb"):
                time.sleep(0.8)
        except OSError:
            pass  # finish was faster and the file is already gone

    thread = threading.Thread(target=opener, daemon=True, name="opener")
    thread.start()
    try:
        run = FinishRun(env, wt).start()
        go.set()
        outcome = run.result(DEADLINE - 1)
    finally:
        go.set()
        thread.join(timeout=DEADLINE)

    assert not thread.is_alive()
    assert_finished_or_whole(env, wt, outcome)
    guard.check(removed=wt.path if outcome is None else None)
    if outcome is not None:
        assert FinishRun(env, wt).start().result(DEADLINE - 1) is None
        assert_finished_or_whole(env, wt, None)
