"""S0-5 acceptance: every RunStatus has a run that produces it, and nothing else is committed."""

from __future__ import annotations

import time

from agent_support import (
    STORY,
    Harness,
    agent_spec,
    branch_head,
    raw,
    result_step,
    run_story,
    say,
    sleep_step,
    spawn_step,
    write_step,
)

from grithstow.agents import RunStatus

TICKET = "S05-TICKET-MARKER: exercise the status."


def test_no_change_when_the_edit_mode_run_writes_nothing(harness: Harness) -> None:
    wt = harness.worktree()
    result = run_story(harness, [say("looked around"), result_step("nothing to do")])

    assert result.status is RunStatus.NO_CHANGE
    assert result.commits == ()
    assert result.changed_paths == ()
    assert result.head_sha == result.base_sha == wt.base_sha
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_droppings_alone_are_no_change(harness: Harness) -> None:
    wt = harness.worktree()
    result = run_story(
        harness,
        [write_step(".remember/notes.md", "memory\n"), result_step("noted")],
    )

    assert result.status is RunStatus.NO_CHANGE
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_timeout_kills_the_whole_child_tree(harness: Harness) -> None:
    marker = harness.root / "grandchild-wrote.txt"
    wt = harness.worktree()
    harness.set_plan([spawn_step(marker, delay=2.5), sleep_step(60)])

    result = harness.runner().run(agent_spec(timeout_s=1), wt, TICKET)

    assert result.status is RunStatus.TIMEOUT
    assert result.commits == ()
    assert result.head_sha == result.base_sha
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha
    # The grandchild would write the marker about 2.5 seconds after it started.
    time.sleep(4.0)
    assert not marker.exists(), "a grandchild outlived the timeout"


def test_non_zero_exit_is_agent_error(harness: Harness) -> None:
    wt = harness.worktree()
    harness.set_plan([say("starting"), result_step("gave up")], exit_code=2)

    result = harness.runner().run(agent_spec(), wt, TICKET)

    assert result.status is RunStatus.AGENT_ERROR
    assert result.exit_code == 2
    assert result.error is not None
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_unreadable_output_is_agent_error(harness: Harness) -> None:
    wt = harness.worktree()
    harness.set_plan([raw("this line is not stream json {{{"), raw("nor this")])

    result = harness.runner().run(agent_spec(), wt, TICKET)

    assert result.status is RunStatus.AGENT_ERROR
    assert result.exit_code == 0
    assert result.error is not None
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_rate_limit_message_is_rate_limited(harness: Harness) -> None:
    wt = harness.worktree()
    harness.set_plan(
        [result_step("rate limit reached, try again later", error=True)], exit_code=1
    )

    result = harness.runner().run(agent_spec(), wt, TICKET)

    assert result.status is RunStatus.RATE_LIMITED
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha
