"""S0-10 acceptance: three ready stories, one at a time, and the loop's boundaries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from loop_kit import (
    BASE_REF,
    FINISHED,
    PROJECT,
    World,
    build_world,
    force_merged,
    loop_api,
    rows_for,
    scenario,
    ticket_spec,
    tier_models,
    tiers,
)

from grithstow.jobs import FileJobStore, State


def _world(tmp_path: Path, tickets: list[dict[str, Any]], **kw: Any) -> World:
    return build_world(tmp_path, scenario(tickets, **kw))


def _d(*ids: str) -> list[dict[str, Any]]:
    return [ticket_spec(i) for i in ids]


def test_three_ready_stories_each_reach_the_queue_in_order_one_at_a_time(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, _d("D-1", "D-2", "D-3"))
    world.run_in_process()
    states = world.states()
    for story in ("D-1", "D-2", "D-3"):
        record = states[story]
        assert record is not None
        assert record.state is State.IN_QUEUE
        assert record.pr is not None
        assert record.built_by == ("codex",)
    assert [e["story"] for e in world.events("wt_start")] == ["D-1", "D-2", "D-3"]
    # one at a time: whenever a fake is called, exactly one job is unfinished
    seen = [e["active"] for k in ("run", "gate", "review") for e in world.events(k)]
    assert seen
    assert set(seen) == {1}
    # story N is at rest before story N+1 gets a worktree
    advances = [(e["story"], e["to"]) for e in world.events("advance")]
    for first, second in (("D-1", "D-2"), ("D-2", "D-3")):
        assert advances.index((first, "in_queue")) < advances.index(
            (second, "preparing")
        )


def test_a_second_run_over_a_finished_queue_changes_nothing(tmp_path: Path) -> None:
    world = _world(tmp_path, _d("D-1", "D-2"))
    world.run_in_process()
    runs, rows = world.count("run"), len(world.ledger_rows())
    trees = {s: world.branch_tree(s) for s in ("D-1", "D-2")}
    world.run_in_process()
    assert world.count("run") == runs
    assert len(world.ledger_rows()) == rows
    assert {s: world.branch_tree(s) for s in ("D-1", "D-2")} == trees
    assert all(
        r is not None and r.state is State.IN_QUEUE for r in world.states().values()
    )


def test_test_writer_runs_before_builder_on_the_routed_tiers(tmp_path: Path) -> None:
    world = _world(tmp_path, _d("D-1"))
    world.run_in_process()
    runs = world.events("run", story="D-1")
    assert [e["role"] for e in runs] == ["test_writer", "builder"]
    writer, builder = runs
    assert (writer["mode"], writer["tier"], writer["spec_vendor"]) == (
        "edit",
        "T2",
        "claude",
    )
    assert writer["model"] == tier_models("T2")["claude"]
    assert (builder["mode"], builder["tier"], builder["spec_vendor"]) == (
        "edit",
        "T3",
        "codex",
    )
    assert builder["model"] == tier_models("T3")["codex"]
    assert writer["vendor"] != builder["vendor"]
    assert "Given D-1" in str(builder["prompt"])
    assert world.branch_commit_count("D-1") == 2
    assert world.branch_files("D-1") >= {"tests/dummy/test_d_1.py", "src/dummy/d_1.py"}


def test_reviewer_is_the_other_vendor_and_one_verdict_is_posted(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, _d("D-1"))
    world.run_in_process()
    reviews = world.events("review", story="D-1")
    assert [e["built_by"] for e in reviews] == [["codex"]]
    assert reviews[0]["head"] == world.branch_head("D-1")
    comments = world.verdict_comments("D-1")
    assert len(comments) == 1
    assert "claude" in comments[0]
    assert world.branch_head("D-1") in comments[0]


def test_unmerged_dependency_stays_queued_with_a_reason_and_never_starts(
    tmp_path: Path,
) -> None:
    tickets = [ticket_spec("D-1"), ticket_spec("D-4", depends_on=("D-1",))]
    world = _world(tmp_path, tickets)
    world.run_in_process()
    waiting = world.states()["D-4"]
    assert waiting is not None
    assert waiting.state is State.QUEUED
    assert "D-1" in waiting.reason
    assert world.events("wt_start", story="D-4") == []
    assert world.events("run", story="D-4") == []
    assert rows_for(world, "D-4") == []
    assert world.remote_branch_sha("D-4") is None
    # D-1 is in the queue, not merged: nothing merges without a person
    assert world.state_of("D-1") is State.IN_QUEUE


def test_a_merged_dependency_lets_the_waiting_story_run(tmp_path: Path) -> None:
    tickets = [ticket_spec("D-1"), ticket_spec("D-4", depends_on=("D-1",))]
    world = _world(tmp_path, tickets)
    force_merged(world, "D-1")
    world.run_in_process()
    assert world.state_of("D-1") is State.MERGED
    assert world.state_of("D-4") is State.IN_QUEUE
    assert world.events("wt_start", story="D-1") == []


def test_a_dependency_cycle_is_refused_and_nothing_starts(tmp_path: Path) -> None:
    tickets = [
        ticket_spec("D-1", depends_on=("D-2",)),
        ticket_spec("D-2", depends_on=("D-1",)),
        ticket_spec("D-3"),
    ]
    world = _world(tmp_path, tickets)
    api = loop_api()
    with (
        pytest.raises(api.LoopConfigError),
        FileJobStore(world.state_dir, PROJECT) as store,
    ):
        world.make_loop(store)
    assert world.events() == []
    assert not list(world.state_dir.rglob("*.jsonl"))
    assert world.ledger_rows() == []


def test_an_unknown_dependency_is_refused_and_nothing_starts(tmp_path: Path) -> None:
    world = _world(tmp_path, [ticket_spec("D-1", depends_on=("D-99",)), *_d("D-2")])
    api = loop_api()
    with (
        pytest.raises(api.LoopConfigError),
        FileJobStore(world.state_dir, PROJECT) as store,
    ):
        world.make_loop(store)
    assert world.events() == []
    assert not list(world.state_dir.rglob("*.jsonl"))


def test_tickets_that_are_not_planned_wait_with_a_reason_and_never_start(
    tmp_path: Path,
) -> None:
    tickets = [
        ticket_spec("D-1", touches=None),
        ticket_spec("D-2", risk=None),
        ticket_spec("D-3", size="XL"),
        ticket_spec("D-4"),
    ]
    world = _world(tmp_path, tickets)
    world.run_in_process()
    states = world.states()
    keywords = {"D-1": "touches", "D-2": "risk", "D-3": "split"}
    for story, word in keywords.items():
        record = states[story]
        assert record is not None
        assert record.state is State.QUEUED
        assert word in record.reason.lower()
        assert world.events("wt_start", story=story) == []
    assert world.state_of("D-4") is State.IN_QUEUE


def test_a_private_ticket_takes_the_normal_route(tmp_path: Path) -> None:
    tickets = [ticket_spec("D-1", private=True), ticket_spec("D-2")]
    world = _world(tmp_path, tickets)
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    assert world.state_of("D-2") is State.IN_QUEUE
    assert world.pr("D-1") is not None


def test_a_stop_file_present_at_start_starts_nothing(tmp_path: Path) -> None:
    world = _world(tmp_path, _d("D-1", "D-2"))
    world.stop_file.write_text("stop", encoding="ascii")
    world.run_in_process()
    assert world.events("wt_start") == []
    assert world.events("run") == []
    assert world.ledger_rows() == []
    assert not any(
        r is not None and r.state not in FINISHED for r in world.states().values()
    )


def test_a_stop_file_created_mid_run_lets_the_story_in_hand_finish(
    tmp_path: Path,
) -> None:
    script = {"D-1": {"gate": [{"stop": True}]}}
    world = _world(tmp_path, _d("D-1", "D-2"), script=script)
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    assert world.events("wt_start", story="D-2") == []
    world.stop_file.unlink()
    world.run_in_process()
    assert world.state_of("D-2") is State.IN_QUEUE


def test_step_takes_one_story_to_rest_per_call(tmp_path: Path) -> None:
    world = _world(tmp_path, _d("D-1", "D-2"))
    assert world.step_in_process() == "D-1"
    assert world.state_of("D-1") is State.IN_QUEUE
    assert world.events("wt_start", story="D-2") == []
    assert world.step_in_process() == "D-2"
    assert world.step_in_process() is None


def test_the_loop_never_merges_and_only_story_branches_leave_the_machine(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, _d("D-1", "D-2", "D-3"))
    before = world.base_sha()
    world.run_in_process()
    assert world.remote_refs() == {
        f"refs/heads/{BASE_REF}",
        "refs/heads/story/D-1",
        "refs/heads/story/D-2",
        "refs/heads/story/D-3",
    }
    assert world.base_sha() == before
    assert world.remote_ref(BASE_REF) == before
    assert {e["branch"] for e in world.events("push")} == {
        "story/D-1",
        "story/D-2",
        "story/D-3",
    }
    assert all(
        r is not None and r.state is not State.MERGED for r in world.states().values()
    )
    assert len(world.pr_files()) == 3
    assert tiers(world, "D-1", "builder") == ["T3"]
