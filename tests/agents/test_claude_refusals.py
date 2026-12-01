"""S0-5 acceptance: a run is refused before the child starts when it must be.

A refusal raises AgentError. The fake never runs (no call is recorded), no transcript is
written, the story branch is untouched, and no secret value appears in the message.
"""

from __future__ import annotations

import secrets
from dataclasses import replace
from pathlib import Path

import pytest
from agent_support import (
    PROMPT,
    STORY,
    Harness,
    agent_spec,
    base_env,
    branch_head,
    expect_refusal,
    git,
    result_step,
    with_mode,
    write_step,
)


def assert_nothing_ran(h: Harness) -> None:
    assert h.calls() == []
    assert not (h.state_dir / "transcripts").exists()
    assert branch_head(h.repo, f"story/{STORY}") == h.worktree().base_sha


@pytest.mark.parametrize("key", ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"])
def test_api_key_for_either_vendor_refuses_the_run(harness: Harness, key: str) -> None:
    value = "canary-" + secrets.token_hex(12)
    wt = harness.worktree()
    harness.set_plan([result_step("should not run")])

    error = expect_refusal(
        lambda: harness.runner(env=base_env({key: value})).run(agent_spec(), wt, PROMPT)
    )

    assert value not in str(error)
    assert_nothing_ran(harness)


def test_worktree_that_is_not_prepared_is_refused(harness: Harness) -> None:
    wt = harness.worktree()
    missing = replace(wt, path=harness.root / "never-created")
    harness.set_plan([result_step("should not run")])

    expect_refusal(lambda: harness.runner().run(agent_spec(), missing, PROMPT))

    assert_nothing_ran(harness)


def test_folder_that_is_not_a_registered_worktree_is_refused(harness: Harness) -> None:
    wt = harness.worktree()
    plain = harness.work_root / "plain-folder"
    plain.mkdir(parents=True)
    harness.set_plan([result_step("should not run")])

    expect_refusal(
        lambda: harness.runner().run(agent_spec(), replace(wt, path=plain), PROMPT)
    )

    assert_nothing_ran(harness)


def test_worktree_on_another_branch_is_refused(harness: Harness) -> None:
    wt = harness.worktree()
    git(wt.path, "switch", "-q", "-c", "elsewhere")
    harness.set_plan([write_step("src/app/feature.py", "x = 1\n"), result_step("no")])

    expect_refusal(lambda: harness.runner().run(agent_spec(), wt, PROMPT))

    assert harness.calls() == []
    assert not (wt.path / "src/app/feature.py").exists()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_unknown_mode_is_refused(harness: Harness) -> None:
    wt = harness.worktree()
    harness.set_plan([result_step("should not run")])
    spec = with_mode(agent_spec(), "full_access")

    expect_refusal(lambda: harness.runner().run(spec, wt, PROMPT))

    assert_nothing_ran(harness)


def test_missing_program_is_refused(harness: Harness) -> None:
    wt = harness.worktree()
    harness.set_plan([result_step("should not run")])
    absent: Path = harness.root / "bin" / "no-such-claude"

    def start() -> object:
        return harness.runner(program=absent).run(agent_spec(), wt, PROMPT)

    expect_refusal(start)

    assert_nothing_ran(harness)
