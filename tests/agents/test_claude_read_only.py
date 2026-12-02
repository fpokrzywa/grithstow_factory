"""S0-5 acceptance: a read_only run may not change the worktree at all.

Assumed (logged in DECISIONS.md): a clean read_only run is OK with nothing committed,
since RunStatus.NO_CHANGE is defined for edit mode only.
"""

from __future__ import annotations

from agent_support import (
    STORY,
    Harness,
    branch_head,
    result_step,
    run_story,
    say,
    write_step,
)

from grithstow.agents import RunStatus


def test_read_only_run_that_changes_nothing_is_ok_and_commits_nothing(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    result = run_story(
        harness,
        [say("reviewed the diff"), result_step("looks fine")],
        mode="read_only",
        role="reviewer",
    )

    assert result.status is RunStatus.OK
    assert result.violations == ()
    assert result.commits == ()
    assert result.head_sha == result.base_sha == wt.base_sha
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_read_only_run_that_edits_inside_touches_is_a_violation(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    result = run_story(
        harness,
        [write_step("src/app/feature.py", "x = 1\n"), result_step("changed it")],
        mode="read_only",
        role="reviewer",
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("src/app/feature.py" in item for item in result.violations)
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha
    assert (wt.path / "src/app/feature.py").is_file()
