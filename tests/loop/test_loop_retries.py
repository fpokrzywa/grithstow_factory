"""S0-10 escalation, review loop, safety rules, lanes and the reset before an attempt."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from loop_kit import (
    World,
    always,
    build_world,
    human_ready,
    prompts,
    rows_for,
    scenario,
    ticket_spec,
    tier_models,
    tiers,
)

from grithstow.jobs import State

FAILURES: dict[str, dict[str, Any]] = {
    "agent_error": {"D-1": {"builder": always(status="agent_error")}},
    "red_gates": {"D-1": {"gate": always(red=True, rule="lint.F401")}},
    "review_changes": {"D-1": {"reviewer": always(changes="rename the helper")}},
}


def _world(
    tmp_path: Path, script: dict[str, Any] | None = None, *, stories: int = 2, **kw: Any
) -> World:
    tickets = [ticket_spec(f"D-{n}") for n in range(1, stories + 1)]
    return build_world(tmp_path, scenario(tickets, script, **kw))


def _states(world: World, story: str) -> list[str]:
    return [r.state.value for r in world.history(story)]


@pytest.mark.parametrize("kind", list(FAILURES))
def test_an_always_failing_story_is_blocked_after_four_attempts_and_the_loop_goes_on(
    tmp_path: Path, kind: str
) -> None:
    world = _world(tmp_path, FAILURES[kind])
    world.run_in_process()
    blocked = world.states()["D-1"]
    assert blocked is not None
    assert blocked.state is State.BLOCKED
    assert blocked.reason.strip()
    assert blocked.attempt == 4
    assert len(world.events("run", story="D-1", role="builder")) == 4
    assert tiers(world, "D-1", "builder") == ["T3", "T3", "T4", "T4"]
    t4 = set(tier_models("T4").values())
    assert {e["model"] for e in world.events("run", story="D-1", tier="T4")} <= t4
    assert world.state_of("D-2") is State.IN_QUEUE
    if kind == "red_gates":
        assert world.remote_branch_sha("D-1") is None
        assert world.pr("D-1") is None
        assert world.count("push", story="D-1") == 0
    if kind == "review_changes":
        assert len(world.pr_files()) == 2
        assert world.pr("D-1") is not None


def test_one_retry_on_the_tier_then_the_next_tier(tmp_path: Path) -> None:
    script = {"D-1": {"builder": [{"status": "agent_error"}] * 2 + [{}]}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert tiers(world, "D-1", "builder") == ["T3", "T3", "T4"]
    assert world.state_of("D-1") is State.IN_QUEUE
    record = world.states()["D-1"]
    assert record is not None and record.attempt == 3
    escalated = [r["escalated_to"] for r in rows_for(world, "D-1", "builder")]
    assert "T4" in escalated


def test_review_changes_sends_the_story_back_with_the_findings(
    tmp_path: Path,
) -> None:
    finding = "rename the helper to slugify_text"
    script = {"D-1": {"reviewer": [{"changes": finding}, {}]}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    first, second = prompts(world, "D-1", "builder")
    assert finding not in first
    assert finding in second
    assert tiers(world, "D-1", "builder") == ["T3", "T3"]
    reentry = [r for r in world.history("D-1") if r.state is State.BUILDING]
    assert [r.attempt for r in reentry][:2] == [1, 2]
    assert reentry[1].reason.strip()
    reviews = world.events("review", story="D-1")
    assert len(reviews) == 2
    assert reviews[0]["head"] != reviews[1]["head"]
    record = world.states()["D-1"]
    assert record is not None
    assert record.head_sha == reviews[1]["head"] == world.branch_head("D-1")


def test_red_gates_are_never_published_and_their_reasons_follow_the_story(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"gate": [{"red": True, "rule": "lint.F401"}, {}]}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    first_gate = world.events("gate", story="D-1")[0]
    assert first_gate["remote_has_branch"] is False
    assert first_gate["pr_exists"] is False
    assert world.state_of("D-1") is State.IN_QUEUE
    assert world.count("push", story="D-1") == 1
    assert world.remote_branch_sha("D-1") == world.branch_head("D-1")
    assert "lint.F401" in prompts(world, "D-1", "builder")[1]
    assert any("lint.F401" in r.reason for r in world.history("D-1"))
    states = _states(world, "D-1")
    assert states.index("gating") < states.index("building", states.index("gating"))
    gate_rows = rows_for(world, "D-1", "gate")
    assert [r["result"] for r in gate_rows] == ["fail-qa", "pass"]


def test_a_gate_report_for_another_head_is_never_published(tmp_path: Path) -> None:
    script = {"D-1": {"gate": always(stale=True)}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert world.state_of("D-1") is State.BLOCKED
    assert world.remote_branch_sha("D-1") is None
    assert world.pr("D-1") is None
    assert "publishing" not in _states(world, "D-1")
    assert world.events("review") == []


def test_a_policy_violation_blocks_at_once_and_the_loop_goes_on(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"builder": always(status="policy_violation")}}
    world = _world(tmp_path, script)
    world.run_in_process()
    blocked = world.states()["D-1"]
    assert blocked is not None
    assert blocked.state is State.BLOCKED
    assert blocked.reason.strip()
    assert len(world.events("run", story="D-1", role="builder")) == 1
    assert world.events("gate", story="D-1") == []
    assert world.remote_branch_sha("D-1") is None
    assert world.pr("D-1") is None
    assert not {"gating", "publishing"} & set(_states(world, "D-1"))
    rows = rows_for(world, "D-1", "builder")
    assert [r["result"] for r in rows] == ["error"]
    assert world.state_of("D-2") is State.IN_QUEUE


def test_a_verdict_for_another_sha_is_not_an_approval(tmp_path: Path) -> None:
    once = _world(
        tmp_path / "once",
        {"D-1": {"reviewer": [{"wrong_sha": True}, {}]}},
        stories=1,
    )
    once.run_in_process()
    assert once.state_of("D-1") is State.IN_QUEUE
    assert once.count("review", story="D-1") == 2
    assert len(once.events("run", story="D-1", role="builder")) == 1
    never = _world(
        tmp_path / "never", {"D-1": {"reviewer": always(wrong_sha=True)}}, stories=1
    )
    never.run_in_process()
    blocked = never.states()["D-1"]
    assert blocked is not None
    assert blocked.state is State.BLOCKED
    assert blocked.reason.strip()
    assert never.count("review", story="D-1") <= 2
    assert "in_queue" not in _states(never, "D-1")


def test_rate_limit_pauses_that_lane_and_a_same_vendor_review_never_happens(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"builder": [{"status": "rate_limited"}, {}]}}
    world = _world(tmp_path, script)
    world.run_in_process()
    codex_runs = world.events("run", vendor="codex")
    assert len(codex_runs) == 1  # the lane is not called again this run
    d1 = world.events("run", story="D-1", role="builder")
    assert d1[1]["spec_vendor"] == "claude"
    assert d1[1]["model"] == tier_models("T3")["claude"]
    first_row = rows_for(world, "D-1", "builder")[0]
    assert first_row["result"] == "error"
    # built by claude, so the reviewer must be codex, which is paused: BLOCKED
    assert world.events("review") == []
    for story in ("D-1", "D-2"):
        record = world.states()[story]
        assert record is not None
        assert record.state is State.BLOCKED
        assert "codex" in record.reason.lower()
    record = world.states()["D-1"]
    assert record is not None and record.built_by == ("claude",)


@pytest.mark.parametrize(("usage", "paused"), [(0.79, False), (0.80, True)])
def test_a_lane_at_eighty_percent_of_its_plan_is_not_used(
    tmp_path: Path, usage: float, paused: bool
) -> None:
    world = _world(tmp_path, stories=1, plan={"codex": usage})
    world.run_in_process()
    codex = world.events("run", vendor="codex")
    if paused:
        assert codex == []
        assert world.events("run", story="D-1", role="builder")[0]["spec_vendor"] == (
            "claude"
        )
        assert world.events("review") == []
    else:
        assert len(codex) == 1
        assert world.state_of("D-1") is State.IN_QUEUE


def test_a_person_moving_a_blocked_story_to_ready_lets_it_go_again(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"builder": [{"status": "policy_violation"}, {}]}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert world.state_of("D-1") is State.BLOCKED
    world.run_in_process()
    assert world.state_of("D-1") is State.BLOCKED  # the loop never unblocks itself
    human_ready(world, "D-1", "policy checked by hand")
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    states = _states(world, "D-1")
    assert states[states.index("blocked") + 1] == "ready"
    assert world.pr("D-1") is not None


def test_a_story_blocked_after_four_attempts_goes_back_to_blocked_without_a_fifth(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"builder": always(status="timeout")}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert world.state_of("D-1") is State.BLOCKED
    human_ready(world, "D-1")
    world.run_in_process()
    record = world.states()["D-1"]
    assert record is not None
    assert record.state is State.BLOCKED
    assert record.attempt == 4
    assert len(world.events("run", story="D-1", role="builder")) == 4


def test_leftovers_of_a_timed_out_run_are_reset_and_never_committed(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"builder": [{"status": "timeout"}, {}]}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    runs = world.events("run", story="D-1", role="builder")
    assert [e["clean"] for e in runs] == [True, True]
    assert "src/dummy/leftover.txt" not in world.branch_files("D-1")
    assert world.branch_commit_count("D-1") == 2
    record = world.states()["D-1"]
    assert record is not None
    assert record.head_sha == world.branch_head("D-1")


def test_an_adapter_must_be_reset_error_leads_to_a_reset_and_a_retry(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"builder": [{"raise": "reset"}, {}]}}
    world = _world(tmp_path, script, stories=1)
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    runs = world.events("run", story="D-1", role="builder")
    assert len(runs) == 2
    assert runs[1]["clean"] is True
    assert "src/dummy/junk.txt" not in world.branch_files("D-1")
    assert world.branch_commit_count("D-1") == 2
