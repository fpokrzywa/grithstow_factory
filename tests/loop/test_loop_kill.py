"""S0-10 kill and resume: the loop runs in a child process that is killed in each state."""

from __future__ import annotations

from pathlib import Path

import pytest
from loop_kit import (
    KILL_POINTS,
    World,
    build_world,
    check_columns,
    heartbeat_stopped,
    ledger_keys,
    rows_for,
    run_child_to_end,
    run_child_until_killed,
    scenario,
    stop_grandchild,
    ticket_spec,
    tiers,
)

from grithstow.jobs import State

# Builder runs seen in total (killed run included) before the story is at rest.
BUILDS_BY_POINT = {
    "after_worktree": 1,
    "during_build": 2,
    "after_commit": 2,
    "after_gates": 1,
    "after_push": 1,
    "after_pr": 1,
    "after_verdict": 1,
    "before_in_queue": 1,
}


def _killed_world(tmp_path: Path, point: str, *, spawn_child: bool = False) -> World:
    tickets = [ticket_spec("D-1"), ticket_spec("D-2")]
    world = build_world(tmp_path, scenario(tickets, spawn_child=spawn_child))
    run_child_until_killed(tmp_path, point)
    return world


def _assert_finished_once(world: World) -> None:
    for story in ("D-1", "D-2"):
        assert world.state_of(story) is State.IN_QUEUE
        # the same commits as an uninterrupted run: tests, then the build
        assert world.branch_commit_count(story) == 2
        assert world.show(story, f"src/dummy/{story.lower().replace('-', '_')}.py") == (
            "VALUE = 1"
        )
        assert world.show(
            story, f"tests/dummy/test_{story.lower().replace('-', '_')}.py"
        ) == ("VALUE = 0")
        assert world.remote_branch_sha(story) == world.branch_head(story)
        pr = world.pr(story)
        assert pr is not None
        assert pr.head_sha == world.branch_head(story)
        assert len(world.verdict_comments(story)) == 1
        record = world.states()[story]
        assert record is not None
        assert record.head_sha == world.branch_head(story)
        assert record.pr is not None
    assert len(world.pr_files()) == 2
    rows = world.ledger_rows()
    check_columns(rows)
    keys = ledger_keys(rows)
    assert len(keys) == len(set(keys)), "a ledger row was written twice"


@pytest.mark.parametrize("point", KILL_POINTS)
def test_a_killed_loop_resumes_to_the_same_commits_one_pr_and_one_verdict(
    tmp_path: Path, point: str
) -> None:
    world = _killed_world(tmp_path, point)
    assert world.state_of("D-1") not in {State.IN_QUEUE, State.MERGED}
    killed_rows = len(world.ledger_rows())
    run_child_to_end(tmp_path)
    _assert_finished_once(world)
    assert (
        len(world.events("run", story="D-1", role="builder"))
        == (BUILDS_BY_POINT[point])
    )
    # a story that was past the review is never reviewed twice
    if point in {"after_verdict", "before_in_queue"}:
        assert world.count("review", story="D-1") == 1
    # rows written before the kill stay and nothing is rewritten
    assert len(world.ledger_rows()) >= killed_rows
    # D-2 was untouched by the kill and ran once
    assert len(world.events("run", story="D-2", role="builder")) == 1


def test_a_killed_build_counts_as_an_attempt_without_raising_the_tier_and_its_child_stops(
    tmp_path: Path,
) -> None:
    world = _killed_world(tmp_path, "during_build", spawn_child=True)
    try:
        record = world.states()["D-1"]
        assert record is not None
        assert record.state is State.BUILDING
        assert record.child_pid is not None
        assert not heartbeat_stopped(world, wait=0.5)  # the child is running
        run_child_to_end(tmp_path)
        assert heartbeat_stopped(world), "the child of the killed build still runs"
        _assert_finished_once(world)
        assert tiers(world, "D-1", "builder") == ["T3", "T3"]
        final = world.states()["D-1"]
        assert final is not None and final.attempt == 2
        errors = [
            r
            for r in rows_for(world, "D-1", "builder")
            if r["result"] == "error" and r["attempt"] == "1"
        ]
        assert len(errors) == 1
        reentries = [
            r
            for r in world.history("D-1")
            if r.state is State.BUILDING and r.attempt > 1
        ]
        assert reentries
        assert all(r.reason.strip() for r in reentries)
    finally:
        stop_grandchild(world)


def test_a_killed_loop_restarted_twice_changes_nothing_the_second_time(
    tmp_path: Path,
) -> None:
    world = _killed_world(tmp_path, "after_push")
    run_child_to_end(tmp_path)
    rows = world.ledger_rows()
    trees = {s: world.branch_tree(s) for s in ("D-1", "D-2")}
    run_child_to_end(tmp_path)
    assert world.ledger_rows() == rows
    assert {s: world.branch_tree(s) for s in ("D-1", "D-2")} == trees
    _assert_finished_once(world)
