"""S0-4 review finding 1: a link made while finish waits must never cost a file outside.

A junction (Windows) or symlink (elsewhere) to a victim folder is created inside an
ignored folder of the worktree while finish waits for a held file. Whatever finish does
afterwards (succeed, or refuse with the worktree whole and registered), every file of the
victim folder must still be there. Also: a link that exists before finish is refused
and nothing is removed, and links to the worktree itself or to a folder inside it never
loop and never reach outside.

Everything lives in pytest's tmp_path; the victim folder holds only files made here.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from worktree_guard import (
    FinishRun,
    Guard,
    assert_finished_or_whole,
    finish_bounded,
    make_victim,
    spawn_link_maker,
    stop_process,
)
from worktree_support import Env, HeldFile, commit_file, link_out, write

from grithstow.worktrees import WorktreeError

LINKS = [".tmp/link", ".venv/link", ".tmp/deep/er/link"]


def link_exists(link: Path) -> bool:
    return os.path.lexists(link)


@pytest.mark.parametrize("creator", ["test-thread", "other-process"])
@pytest.mark.parametrize("where", LINKS)
def test_a_link_made_during_the_wait_never_costs_a_file_outside(
    env: Env, tmp_path: Path, where: str, creator: str
) -> None:
    wt = env.start()
    victim = make_victim(tmp_path)
    guard = Guard.make(env, victim)
    link = wt.path / where
    lock = HeldFile(wt.path / ".tmp" / "locks")
    lock.hold()
    run = FinishRun(env, wt).start()
    child: subprocess.Popen[bytes] | None = None
    try:
        time.sleep(0.7)  # finish is now waiting for the held file
        if creator == "test-thread":
            link_out(link, victim)
        else:
            child = spawn_link_maker(link, victim, 0.0)
            child.wait(timeout=10)
        time.sleep(0.3)
    finally:
        if child is not None:
            stop_process(child)
        lock.release()
    outcome = run.result()

    assert_finished_or_whole(env, wt, outcome)
    guard.check(removed=wt.path if outcome is None else None)


@pytest.mark.parametrize("where", [*LINKS, "docs/link"])
def test_a_link_that_exists_before_finish_is_refused_and_nothing_is_removed(
    env: Env, tmp_path: Path, where: str
) -> None:
    wt = env.start()
    victim = make_victim(tmp_path)
    guard = Guard.make(env, victim)
    keep = write(wt.path / ".tmp" / "keep.txt", "keep\n")
    link_out(wt.path / where, victim)

    outcome = finish_bounded(env, wt)

    posix_venv_link = os.name != "nt" and where.startswith(".venv")
    if posix_venv_link:
        # The contract unlinks (and never follows) the symlinks of a virtual environment.
        assert_finished_or_whole(env, wt, outcome)
    else:
        assert isinstance(outcome, WorktreeError), "a link that leaves the worktree"
        assert_finished_or_whole(env, wt, outcome)
        assert keep.read_text(encoding="utf-8") == "keep\n"
        assert link_exists(wt.path / where)
    guard.check(removed=wt.path if outcome is None else None)


@pytest.mark.parametrize("where", [".tmp/loop", ".venv/loop"])
@pytest.mark.parametrize("target", ["worktree itself", "folder inside it"])
def test_a_link_to_the_worktree_or_to_a_folder_inside_it_never_loops_or_reaches_out(
    env: Env, tmp_path: Path, where: str, target: str
) -> None:
    wt = env.start()
    tracked = commit_file(wt.path, "src/app/a.py", "a = 1\n", "S0-4: add a")
    assert tracked
    victim = make_victim(tmp_path)
    guard = Guard.make(env, victim)
    destination = wt.path if target == "worktree itself" else wt.path / "src"
    link_out(wt.path / where, destination)

    outcome = finish_bounded(env, wt)  # fails the test when finish loops or hangs

    assert_finished_or_whole(env, wt, outcome)
    if outcome is not None:
        assert (wt.path / "src" / "app" / "a.py").read_text(encoding="utf-8") == (
            "a = 1\n"
        )
    guard.check(removed=wt.path if outcome is None else None)
