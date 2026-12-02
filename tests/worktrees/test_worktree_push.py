"""S0-4 criterion 7: push sends exactly refs/heads/story/<id> to the configured remote.

Acceptance: push refuses main, phase/*, a tag, a changed branch name, a detached HEAD
and a remote that is not this project's. It never forces and never passes --no-verify;
that is checked by behaviour, not by recording git argv (assumption A9): a
non-fast-forward push must fail with the remote unchanged, and a pre-push hook that
always refuses must run, so the push cannot have skipped hooks. A refused push leaves
the remote with no refs.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest
from worktree_support import (
    BASE_REF,
    Env,
    commit_file,
    git,
    ref_sha,
    remote_refs,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError


def committed(env: Env) -> Worktree:
    wt = env.start()
    commit_file(wt.path, "src/app/a.py", "a = 1\n", "S0-4: add a")
    return wt


def test_push_sends_exactly_the_story_branch_to_the_configured_remote(env: Env) -> None:
    wt = committed(env)

    env.gw().push(wt)

    assert remote_refs(env.remote) == {
        "refs/heads/story/S0-4": ref_sha(env.repo, "story/S0-4"),
    }


@pytest.mark.parametrize(
    "branch",
    [
        "main",
        "phase/p1",
        "refs/tags/v0.1.0",
        "story/S0-9",
        "story/S0-4/../../main",
    ],
)
def test_push_refuses_any_branch_name_other_than_the_story_branch(
    env: Env, branch: str
) -> None:
    wt = committed(env)
    git(env.repo, "tag", "v0.1.0", BASE_REF)
    fake = dataclasses.replace(wt, branch=branch)

    with pytest.raises(WorktreeError):
        env.gw().push(fake)

    assert remote_refs(env.remote) == {}


def test_push_refuses_a_checkout_on_another_branch_than_the_worktree_names(
    env: Env,
) -> None:
    wt = committed(env)
    git(wt.path, "checkout", "-q", "-b", "story/S0-9")

    with pytest.raises(WorktreeError):
        env.gw().push(wt)

    assert remote_refs(env.remote) == {}


def test_push_refuses_a_detached_head(env: Env) -> None:
    wt = committed(env)
    git(wt.path, "checkout", "-q", "--detach")

    with pytest.raises(WorktreeError):
        env.gw().push(wt)

    assert remote_refs(env.remote) == {}


def test_push_refuses_a_checkout_of_a_tag(env: Env) -> None:
    wt = committed(env)
    git(env.repo, "tag", "v0.1.0", BASE_REF)
    git(wt.path, "checkout", "-q", "v0.1.0")

    with pytest.raises(WorktreeError):
        env.gw().push(wt)

    assert remote_refs(env.remote) == {}


def test_push_refuses_a_remote_that_is_not_this_projects(env: Env) -> None:
    wt = committed(env)
    git(
        env.repo,
        "remote",
        "set-url",
        "origin",
        "https://git.invalid/other/project.git",
    )

    with pytest.raises(WorktreeError):
        env.gw().push(wt)

    assert remote_refs(env.remote) == {}


def test_push_refuses_a_non_fast_forward_and_leaves_the_remote_unchanged(
    env: Env,
) -> None:
    wt = committed(env)
    env.gw().push(wt)
    pushed = ref_sha(env.repo, "story/S0-4")
    tree = git(env.repo, "rev-parse", f"{pushed}^{{tree}}")
    other = git(
        env.repo, "commit-tree", tree, "-p", pushed, "-m", "someone else on the remote"
    )
    git(env.repo, "push", "-q", env.remote.as_posix(), f"{other}:refs/heads/story/S0-4")
    commit_file(wt.path, "src/app/b.py", "b = 1\n", "S0-4: add b")

    with pytest.raises(WorktreeError):
        env.gw().push(wt)

    assert remote_refs(env.remote) == {"refs/heads/story/S0-4": other}


def test_push_never_bypasses_the_pre_push_hook_and_never_forces(
    env: Env, tmp_path: Path
) -> None:
    wt = committed(env)
    marker = tmp_path / "hook-ran.txt"
    hook = env.repo / ".git" / "hooks" / "pre-push"
    write(
        hook,
        "#!/bin/sh\n"
        f"echo ran >> '{marker.as_posix()}'\n"
        "echo 'refused by the S0-4 test hook' >&2\n"
        "exit 1\n",
    )
    if os.name != "nt":
        os.chmod(hook, 0o755)

    with pytest.raises(WorktreeError):
        env.gw().push(wt)

    assert marker.is_file(), "the pre-push hook did not run: a hook was bypassed"
    assert remote_refs(env.remote) == {}
