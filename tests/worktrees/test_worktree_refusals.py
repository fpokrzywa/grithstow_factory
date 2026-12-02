"""S0-4 criterion 3: finish refuses a path that is not its own worktree and deletes nothing.

Refused: a path outside work_root (even one git lists), a folder under work_root that
git does not list, the main checkout, and a folder containing a junction or symlink that
points outside the worktree. The target outside the worktree must survive untouched.
Each Worktree here is a real one with its path replaced, because a Worktree is only
ever produced by start.
"""

from __future__ import annotations

import dataclasses

import pytest
from worktree_support import (
    BASE_REF,
    Env,
    branch_exists,
    current_branch,
    git,
    link_out,
    registered,
    write,
)

from grithstow.worktrees import WorktreeError


def test_finish_refuses_a_worktree_outside_work_root_and_keeps_it(env: Env) -> None:
    wt = env.start()
    outside = env.repo.parent / "elsewhere" / "wt"
    git(
        env.repo,
        "worktree",
        "add",
        "-q",
        "-b",
        "elsewhere",
        outside.as_posix(),
        BASE_REF,
    )
    keep = write(outside / "keep.txt", "keep\n")
    registrations_before = registered(env.repo)
    fake = dataclasses.replace(wt, path=outside)

    with pytest.raises(WorktreeError):
        env.gw().finish(fake)

    assert keep.read_text(encoding="utf-8") == "keep\n"
    assert outside.resolve() in registrations_before
    assert outside.resolve() in registered(env.repo)


def test_finish_refuses_a_folder_under_work_root_that_git_does_not_list(
    env: Env,
) -> None:
    wt = env.start()
    loose = env.work_root / "loose"
    keep = write(loose / "keep.txt", "keep\n")
    fake = dataclasses.replace(wt, path=loose)

    with pytest.raises(WorktreeError):
        env.gw().finish(fake)

    assert keep.read_text(encoding="utf-8") == "keep\n"
    assert loose.resolve() not in registered(env.repo)


def test_finish_refuses_the_main_checkout(env: Env) -> None:
    wt = env.start()
    fake = dataclasses.replace(wt, path=env.repo)

    with pytest.raises(WorktreeError):
        env.gw().finish(fake)

    assert (env.repo / "README.md").read_text(encoding="utf-8") == "base\n"
    assert (env.repo / ".git").exists()
    assert current_branch(env.repo) == "main"
    assert env.repo.resolve() in registered(env.repo)


@pytest.mark.parametrize("link_dir", [".tmp", "docs"])
def test_finish_refuses_a_link_that_points_outside_and_leaves_its_target(
    env: Env, link_dir: str
) -> None:
    wt = env.start()
    victim = env.repo.parent / "victim"
    keep = write(victim / "keep.txt", "keep\n")
    link_out(wt.path / link_dir / "link", victim)

    with pytest.raises(WorktreeError):
        env.gw().finish(wt)

    assert keep.read_text(encoding="utf-8") == "keep\n"
    assert victim.is_dir()
    assert wt.path.is_dir()
    assert wt.path.resolve() in registered(env.repo)
    assert branch_exists(env.repo, "story/S0-4")
