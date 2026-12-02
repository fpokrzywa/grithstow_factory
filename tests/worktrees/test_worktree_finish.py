"""S0-4 criterion 2: finish removes the worktree and keeps the branch and its commits.

Acceptance: on finish, the worktree is removed. Refused with uncommitted work (tracked
edits, staged changes, untracked files that are not ignored), and nothing is removed.
Ignored folders such as .venv and .tmp do not block it. A locked file is retried; if it
stays locked the call raises WorktreeError and the folder stays registered.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from worktree_support import (
    Env,
    HeldFile,
    branch_exists,
    commit_file,
    git,
    ref_sha,
    registered,
    staged_paths,
    write,
)

from grithstow.worktrees import WorktreeError


def assert_worktree_survives(env: Env, path: Path) -> None:
    assert path.is_dir()
    assert path.resolve() in registered(env.repo)
    assert branch_exists(env.repo, "story/S0-4")


def test_finish_removes_the_folder_and_registration_and_keeps_branch_and_commits(
    env: Env,
) -> None:
    wt = env.start()
    sha = commit_file(wt.path, "src/app/a.py", "a = 1\n", "S0-4: add a")

    env.gw().finish(wt)

    assert not wt.path.exists()
    assert wt.path.resolve() not in registered(env.repo)
    assert branch_exists(env.repo, "story/S0-4")
    assert ref_sha(env.repo, "story/S0-4") == sha


def test_finish_refuses_tracked_edits_and_removes_nothing(env: Env) -> None:
    wt = env.start()
    edited = write(wt.path / "README.md", "edited\n")

    with pytest.raises(WorktreeError):
        env.gw().finish(wt)

    assert edited.read_text(encoding="utf-8") == "edited\n"
    assert_worktree_survives(env, wt.path)


def test_finish_refuses_staged_changes_and_removes_nothing(env: Env) -> None:
    wt = env.start()
    write(wt.path / "src" / "app" / "staged.py", "s = 1\n")
    git(wt.path, "add", "--", "src/app/staged.py")

    with pytest.raises(WorktreeError):
        env.gw().finish(wt)

    assert staged_paths(wt.path) == "src/app/staged.py"
    assert_worktree_survives(env, wt.path)


def test_finish_refuses_untracked_files_that_are_not_ignored(env: Env) -> None:
    wt = env.start()
    notes = write(wt.path / "notes.txt", "todo\n")

    with pytest.raises(WorktreeError):
        env.gw().finish(wt)

    assert notes.read_text(encoding="utf-8") == "todo\n"
    assert_worktree_survives(env, wt.path)


def test_finish_removes_ignored_venv_and_tmp_without_refusing(env: Env) -> None:
    wt = env.start()
    write(wt.path / ".venv" / "pyvenv.cfg", "home = x\n")
    write(wt.path / ".tmp" / "cache" / "blob.bin", "blob\n")

    env.gw().finish(wt)

    assert not wt.path.exists()
    assert wt.path.resolve() not in registered(env.repo)
    assert branch_exists(env.repo, "story/S0-4")


def test_finish_retries_a_locked_file_and_succeeds_once_it_is_released(
    env: Env,
) -> None:
    wt = env.start()
    lock = HeldFile(wt.path / ".tmp" / "locks")
    lock.hold()
    releaser = threading.Timer(1.0, lock.release)
    releaser.start()
    try:
        env.gw().finish(wt)
    finally:
        releaser.cancel()
        lock.release()

    assert not wt.path.exists()
    assert wt.path.resolve() not in registered(env.repo)
    assert branch_exists(env.repo, "story/S0-4")


def test_finish_raises_when_a_file_stays_locked_and_keeps_the_folder_registered(
    env: Env,
) -> None:
    wt = env.start()
    lock = HeldFile(wt.path / ".tmp" / "locks")
    lock.hold()
    try:
        with pytest.raises(WorktreeError) as refusal:
            env.gw().finish(wt)
    finally:
        lock.release()

    assert str(refusal.value).strip(), "the refusal needs a plain-English message"
    assert_worktree_survives(env, wt.path)
