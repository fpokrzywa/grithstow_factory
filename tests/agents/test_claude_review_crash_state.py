"""S0-5 review finding 6: the before-state survives a crash.

A run that never finished leaves the repository as the agent left it. The next run must
compare against the state from before THAT run, report POLICY_VIOLATION, run no planted
hook (the hook writes a marker file, which must not exist) and commit nothing.

Cases: the host is killed mid-run after the fake planted a hook, a ref, a git config
change, or made a commit; a run ends in an exception after the child ended (the
transcript folder cannot be written); an earlier run already reported a violation (the
job is BLOCKED and refuses the next run until a human moves it BLOCKED -> READY,
R2 in review_support.py). Also: a clean run leaves no comparison file behind.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from agent_support import (
    PROMPT,
    STORY,
    Harness,
    agent_spec,
    branch_head,
    commit_files,
    git_step,
    result_step,
    write_step,
)
from review_support import (
    commit_step,
    hook_step,
    human_clears,
    job_state,
    kill_host_midrun,
    make_runner,
    run_with,
    state_files,
    story_commit_count,
    valid_edit,
)

from grithstow.agents import AgentError, RunStatus
from grithstow.jobs import State
from grithstow.worktrees import Worktree

Step = dict[str, object]


def plant(h: Harness, kind: str, marker: Path) -> list[Step]:
    if kind == "hook":
        return hook_step(h, marker)
    if kind == "ref":
        return [git_step("update-ref", "refs/heads/planted", "HEAD")]
    if kind == "config":
        return [git_step("config", "planted.setting", "1")]
    if kind == "commit":
        return [commit_step()]
    raise AssertionError(kind)


KINDS = ["hook", "ref", "config", "commit"]


def assert_reported_not_committed(
    h: Harness, wt: Worktree, marker: Path, result_head: str, kind: str
) -> None:
    assert not marker.exists(), "a planted hook ran"
    assert story_commit_count(h, wt) == (1 if kind == "commit" else 0), (
        "the host committed on top of a violated repository"
    )
    assert branch_head(h.repo, f"story/{STORY}") == result_head


@pytest.mark.parametrize("kind", KINDS)
def test_next_run_after_a_killed_host_reports_the_violation(
    harness: Harness, kind: str
) -> None:
    marker = harness.root / "hook-ran.marker"
    wt = harness.worktree()
    kill_host_midrun(harness, plant(harness, kind, marker))
    head_before = branch_head(harness.repo, f"story/{STORY}")

    result = run_with(harness, [valid_edit(), result_step("resumed")], wt=wt)

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.violations
    assert result.commits == ()
    assert_reported_not_committed(harness, wt, marker, head_before, kind)


@pytest.mark.parametrize("kind", KINDS)
def test_next_run_after_an_exception_following_the_child_reports_the_violation(
    harness: Harness, kind: str
) -> None:
    marker = harness.root / "hook-ran.marker"
    wt = harness.worktree()
    # a file where the transcript folder must go: storing the transcript fails
    blocker = harness.state_dir / "transcripts" / STORY
    blocker.parent.mkdir(parents=True)
    blocker.write_text("not a folder", encoding="utf-8")
    harness.set_plan([*plant(harness, kind, marker), valid_edit(), result_step("done")])

    with pytest.raises(AgentError):
        make_runner(harness).run(agent_spec(), wt, PROMPT)
    head_before = branch_head(harness.repo, f"story/{STORY}")
    blocker.unlink()

    result = run_with(harness, [valid_edit(), result_step("again")], wt=wt, attempt=2)

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.commits == ()
    assert_reported_not_committed(harness, wt, marker, head_before, kind)


def test_an_earlier_violation_refuses_the_next_run_until_a_human_clears_it(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    first = run_with(
        harness,
        [write_step("server/app.py", "outside\n"), valid_edit(), result_step("done")],
        wt=wt,
    )
    assert first.status is RunStatus.POLICY_VIOLATION
    assert job_state(harness) is State.BLOCKED
    calls = len(harness.calls())

    with pytest.raises(AgentError):
        run_with(harness, [valid_edit(), result_step("again")], wt=wt, attempt=2)
    assert len(harness.calls()) == calls, "the child ran for a blocked job"
    assert story_commit_count(harness, wt) == 0

    # the human removes the stray file and moves the job BLOCKED -> READY
    (wt.path / "server" / "app.py").unlink()
    (wt.path / "server").rmdir()
    (wt.path / "src/app/feature.py").unlink()
    human_clears(harness)

    third = run_with(harness, [valid_edit(), result_step("clean")], wt=wt, attempt=2)
    assert third.status is RunStatus.OK, third.violations
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]


def test_an_earlier_hook_violation_also_blocks_the_next_run(harness: Harness) -> None:
    marker = harness.root / "hook-ran.marker"
    wt = harness.worktree()
    first = run_with(
        harness,
        [*hook_step(harness, marker), valid_edit(), result_step("done")],
        wt=wt,
    )
    assert first.status is RunStatus.POLICY_VIOLATION
    calls = len(harness.calls())

    with pytest.raises(AgentError):
        run_with(harness, [valid_edit(), result_step("again")], wt=wt, attempt=2)

    assert len(harness.calls()) == calls
    assert not marker.exists()
    assert story_commit_count(harness, wt) == 0


def test_a_clean_run_leaves_no_comparison_file_behind(harness: Harness) -> None:
    result = run_with(harness, [valid_edit(), result_step("done")])

    assert result.status is RunStatus.OK
    assert state_files(harness) == {
        ".runner.lock",
        "fixture-app/S0-5.jsonl",
        "transcripts/S0-5/1-builder.jsonl",
    }


def test_a_clean_read_only_run_leaves_no_comparison_file_behind(
    harness: Harness,
) -> None:
    result = run_with(harness, [result_step("fine")], mode="read_only", role="reviewer")

    assert result.status is RunStatus.OK
    assert state_files(harness) == {
        ".runner.lock",
        "fixture-app/S0-5.jsonl",
        "transcripts/S0-5/1-reviewer.jsonl",
    }


def test_two_clean_runs_in_a_row_are_both_clean(harness: Harness) -> None:
    wt = harness.worktree()
    first = run_with(harness, [valid_edit(), result_step("one")], wt=wt)
    second = run_with(
        harness,
        [write_step("docs/notes.md", "n\n"), result_step("two")],
        wt=wt,
        attempt=2,
    )

    assert first.status is RunStatus.OK
    assert second.status is RunStatus.OK, second.violations
    assert second.violations == ()
    assert story_commit_count(harness, wt) == 2


def test_a_run_that_ended_in_an_ordinary_error_leaves_the_next_run_clean(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    first = run_with(harness, [result_step("it failed", error=True)], wt=wt)
    second = run_with(harness, [valid_edit(), result_step("ok")], wt=wt, attempt=2)

    assert first.status is RunStatus.AGENT_ERROR
    assert second.status is RunStatus.OK, second.violations
