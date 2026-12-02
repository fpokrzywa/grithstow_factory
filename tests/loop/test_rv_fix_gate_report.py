"""RV-fix: the loop hands the saved gate report to the reviewer (A) and says why a
builder run failed when it changed nothing (C, LV-16).

Everything runs on the loop_kit World: real worktrees, job store and local PR host, fake
agents, gates and reviewer. A restart is a second RunLoop over the same state folder after
the first one's reviewer crashed with a BaseException, which leaves the job in REVIEWING.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from loop_kit import (
    PROJECT,
    FakeReviewer,
    Verdict,
    World,
    always,
    build_world,
    scenario,
    ticket_spec,
)

from grithstow.agents import Vendor
from grithstow.gates import GateReport
from grithstow.jobs import FileJobStore, State
from grithstow.loop.journal import read_report
from grithstow.prs import PullRequest
from grithstow.tickets import Ticket
from grithstow.worktrees import Worktree

NO_REPORT = "No passing gate report for the reviewed head."
NO_CHANGE = "Builder made no change."
FAILED = "Builder run failed."


class ReviewerCrash(BaseException):
    """Stops a first loop at REVIEWING, as a kill would; nothing catches it."""


class CrashingReviewer(FakeReviewer):
    def review(
        self,
        ticket: Ticket,
        wt: Worktree,
        pr: PullRequest,
        built_by: frozenset[Vendor],
        *,
        gates: GateReport | None = None,
    ) -> tuple[Verdict, ...]:
        self.gates_seen.append(gates)
        raise ReviewerCrash


def one_story(tmp_path: Path, script: Mapping[str, Any] | None = None) -> World:
    return build_world(
        tmp_path,
        scenario([ticket_spec("D-1")], cast("Any", script)),
    )


def gate_receipts(world: World) -> list[Path]:
    """The saved gate reports: receipts next to the ledger that hold gate results."""
    folder = world.ledger_path.with_suffix(".receipts")
    found: list[Path] = []
    for path in sorted(folder.glob("*.json")):
        raw: object = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and ("results" in raw or "unavailable" in raw):
            found.append(path)
    return found


def run_until_reviewing(world: World) -> CrashingReviewer:
    """Run the loop until the reviewer is first called; it crashes and the job rests."""
    reviewer = CrashingReviewer(world)
    with FileJobStore(world.state_dir, PROJECT) as store:
        world.jobs = store
        loop = world.make_loop(store, reviewer=reviewer)
        with pytest.raises(ReviewerCrash):
            loop.run()
    assert world.state_of("D-1") is State.REVIEWING
    return reviewer


def restart(world: World) -> FakeReviewer:
    """A fresh loop over the same state; its reviewer approves and records what it got."""
    reviewer = FakeReviewer(world)
    with FileJobStore(world.state_dir, PROJECT) as store:
        world.jobs = store
        world.make_loop(store, reviewer=reviewer).run()
    return reviewer


def edit_receipt(path: Path, **changes: object) -> None:
    raw = cast("dict[str, object]", json.loads(path.read_text(encoding="utf-8")))
    raw.update(changes)
    path.write_text(json.dumps(raw), encoding="utf-8")


def last_reason(world: World, story: str) -> str:
    return world.history(story)[-1].reason


# ---- A: the loop reads the saved report and passes it on ---------------------------------


def test_the_reviewer_gets_the_saved_gate_report_of_the_reviewed_head(
    tmp_path: Path,
) -> None:
    world = one_story(tmp_path)
    reviewer = FakeReviewer(world)
    with FileJobStore(world.state_dir, PROJECT) as store:
        world.jobs = store
        world.make_loop(store, reviewer=reviewer).run()
    assert world.state_of("D-1") is State.IN_QUEUE
    assert len(reviewer.gates_seen) == 1
    gates = reviewer.gates_seen[0]
    assert gates is not None
    assert gates.head_sha == world.branch_head("D-1")
    assert gates.story_id == "D-1"
    assert gates.passed
    (receipt,) = gate_receipts(world)
    assert gates == read_report(receipt)
    assert world.count("gate", story="D-1") == 1


def test_after_a_restart_in_reviewing_the_report_comes_from_the_receipt(
    tmp_path: Path,
) -> None:
    world = one_story(tmp_path)
    crashed = run_until_reviewing(world)
    assert len(crashed.gates_seen) == 1
    assert crashed.gates_seen[0] is not None
    reviewer = restart(world)
    assert world.state_of("D-1") is State.IN_QUEUE
    assert len(reviewer.gates_seen) == 1
    gates = reviewer.gates_seen[0]
    assert gates is not None
    (receipt,) = gate_receipts(world)
    assert gates == read_report(receipt)
    assert gates == crashed.gates_seen[0]
    assert gates.head_sha == world.branch_head("D-1")
    assert world.count("gate", story="D-1") == 1


@pytest.mark.parametrize(
    "case", ["missing", "unavailable", "other_head", "other_story", "not_passed"]
)
def test_no_passing_report_for_the_reviewed_head_blocks_and_the_reviewer_is_not_called(
    case: str, tmp_path: Path
) -> None:
    world = one_story(tmp_path)
    run_until_reviewing(world)
    (receipt,) = gate_receipts(world)
    if case == "missing":
        receipt.unlink()
    elif case == "unavailable":
        receipt.write_text(json.dumps({"unavailable": True}), encoding="utf-8")
    elif case == "other_head":
        edit_receipt(receipt, head_sha="0" * 40)
    elif case == "other_story":
        edit_receipt(receipt, story_id="OTHER-1")
    else:
        edit_receipt(receipt, passed=False)
    reviewer = restart(world)
    assert reviewer.gates_seen == []
    assert world.count("review", story="D-1") == 0
    assert world.state_of("D-1") is State.BLOCKED
    assert last_reason(world, "D-1") == NO_REPORT
    assert world.count("gate", story="D-1") == 1
    assert world.verdict_comments("D-1") == []


# ---- C: LV-16, a builder run with no change is named as such -----------------------------


def builder_reasons(world: World) -> list[str]:
    """Reasons of the records that start builder attempt 2 and later."""
    return [
        r.reason
        for r in world.history("D-1")
        if r.state is State.BUILDING and r.attempt > 1
    ]


def test_a_builder_run_with_no_change_is_retried_as_made_no_change(
    tmp_path: Path,
) -> None:
    world = one_story(
        tmp_path,
        {"D-1": {"builder": [{"status": "no_change"}, {"status": "ok"}]}},
    )
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    assert world.count("run", story="D-1", role="builder") == 2
    assert builder_reasons(world) == [NO_CHANGE]


def test_four_no_change_runs_block_at_attempt_four_with_the_no_change_reason(
    tmp_path: Path,
) -> None:
    world = one_story(tmp_path, {"D-1": {"builder": always(status="no_change")}})
    world.run_in_process()
    record = world.history("D-1")[-1]
    assert record.state is State.BLOCKED
    assert record.attempt == 4
    assert record.reason == NO_CHANGE
    assert world.count("run", story="D-1", role="builder") == 4
    assert builder_reasons(world) == [NO_CHANGE, NO_CHANGE, NO_CHANGE]
    assert world.remote_branch_sha("D-1") is None


def test_other_builder_failures_keep_the_builder_run_failed_reason(
    tmp_path: Path,
) -> None:
    world = one_story(tmp_path, {"D-1": {"builder": always(status="agent_error")}})
    world.run_in_process()
    record = world.history("D-1")[-1]
    assert record.state is State.BLOCKED
    assert record.attempt == 4
    assert record.reason == FAILED
    assert builder_reasons(world) == [FAILED, FAILED, FAILED]


def test_a_failure_then_no_change_reports_each_reason_for_its_own_attempt(
    tmp_path: Path,
) -> None:
    script: Mapping[str, Sequence[Mapping[str, str]]] = {
        "builder": [
            {"status": "agent_error"},
            {"status": "no_change"},
            {"status": "ok"},
        ]
    }
    world = one_story(tmp_path, {"D-1": script})
    world.run_in_process()
    assert world.state_of("D-1") is State.IN_QUEUE
    assert builder_reasons(world) == [FAILED, NO_CHANGE]
