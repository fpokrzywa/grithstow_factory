"""S0-4 criterion 5: story ids follow the S0-2 rule; a refused id creates nothing.

The refused ids are the S0-2 ones (path escapes, a folder separator, a Windows device
name, and the empty string) plus a few more of the same kind. A refused start leaves
work_root, the branches, the worktree registrations and the sync calls unchanged.
"""

from __future__ import annotations

import pytest
from worktree_support import Env, git, registrations

from grithstow.worktrees import WorktreeError

REFUSED_IDS: tuple[str, ...] = (
    "../x",
    "a/b",
    "CON.1-1",
    "",
    "..\\x",
    "S0-4/../x",
    "S0-4\\x",
    ".S0-4",
)


@pytest.mark.parametrize("story", REFUSED_IDS)
def test_an_id_the_s0_2_rule_refuses_is_refused_before_anything_is_created(
    env: Env, story: str
) -> None:
    branches_before = git(env.repo, "branch", "--list")
    registrations_before = registrations(env.repo)

    with pytest.raises(WorktreeError):
        env.start(story)

    assert not env.work_root.exists()
    assert env.sync.calls == []
    assert git(env.repo, "branch", "--list") == branches_before
    assert registrations(env.repo) == registrations_before


@pytest.mark.parametrize("story", ["S0-4", "S10-12"])
def test_an_id_the_s0_2_rule_accepts_gets_its_own_story_branch(
    env: Env, story: str
) -> None:
    wt = env.start(story)

    assert wt.story_id == story
    assert wt.branch == f"story/{story}"
