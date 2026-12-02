"""LV-fix attempt 3: AC14 (a leftover exempt cache does not re-block a story a person
moves to READY) and AC15 (the loop resets the worktree before every review).

A fake builder commits a change inside touches and leaves ignored files behind
(`src/dummy/fast.pyd`, `build/x`, `.coverage`, `.venv/pyvenv.cfg`). A fake reviewer records
the worktree listing when it starts. Gates are a fake that passes; PRs are the real local
host and opener. No network, no real claude or codex.

Interfaces assumed (lv_fix_kit K3): StoryPrOpener.publish reads the boundary profile
through grithstow.prs.story.default_factory_root().
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from loop_kit import (
    ROUTING_PATH,
    Blocking,
    Verdict,
    git,
    make_ticket,
    ticket_spec,
    tier_models,
    write_text,
)
from lv_fix_kit import (
    PRODUCT,
    AgentLog,
    CommittingAgent,
    Product,
    ReviewerSpy,
    SelfBlockingRunner,
    drive_loop,
    isolate_git,
    job_history,
    make_factory_root,
    make_product,
    passing_report,
)

import grithstow.prs.story as story_module
from grithstow.agents import AgentRunner, AgentSpec, RunResult, Vendor
from grithstow.gates import GateReport
from grithstow.jobs import FileJobStore, State
from grithstow.ledger import Ledger
from grithstow.loop import RunLoop
from grithstow.prs import LocalPrHost, StoryPrOpener
from grithstow.prs.story import worktree_head
from grithstow.tickets import Ticket
from grithstow.worktrees import GitWorktrees, Worktree

GATE_NAME = f"local/{PRODUCT}"
LEFTOVERS = ("src/dummy/fast.pyd", "build/x")


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


def add_ignores(product: Product, text: str) -> None:
    ignore = product.repo / ".gitignore"
    ignore.write_text(
        ignore.read_text(encoding="utf-8") + text, encoding="utf-8", newline="\n"
    )
    git(product.repo, "add", ".gitignore")
    git(product.repo, "commit", "-q", "-m", "ignore build output")


def listing(path: Path) -> set[str]:
    return {
        p.relative_to(path).as_posix()
        for p in path.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(path).parts[:1]
    }


class LeavingBuilder(CommittingAgent):
    """Commits inside touches and leaves ignored files, as a builder that ran tools does."""

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        if agent.role == "builder":
            for name in (*LEFTOVERS, ".coverage", ".venv/pyvenv.cfg"):
                write_text(worktree.path / name, "left behind\n")
        return super().run(agent, worktree, prompt)


class PassingGates:
    def run(
        self,
        worktree: Path,
        *,
        base_sha: str,
        story_id: str,
        stage: Literal["local", "ci"],
    ) -> GateReport:
        head = git(worktree, "rev-parse", "HEAD")
        return passing_report(GATE_NAME, story_id, base_sha, head, stage)


@dataclass
class RecordingReviewer:
    """Records the worktree listing at the start of each review; CHANGES `changes` times."""

    changes: int = 0
    seen: list[set[str]] = field(default_factory=list[set[str]])
    heads: list[str] = field(default_factory=list[str])
    gates_seen: list[GateReport | None] = field(default_factory=list[GateReport | None])

    def review(
        self,
        ticket: Ticket,
        wt: Worktree,
        pr: Any,
        built_by: frozenset[Vendor],
        *,
        gates: GateReport | None = None,
    ) -> tuple[Verdict, ...]:
        self.gates_seen.append(gates)
        self.seen.append(listing(wt.path))
        self.heads.append(worktree_head(wt))
        verdict = ReviewerSpy().review(ticket, wt, pr, built_by)
        if len(self.seen) <= self.changes:
            verdict = tuple(
                Verdict(
                    schema_version=v.schema_version,
                    story_id=v.story_id,
                    head_sha=v.head_sha,
                    nonce=v.nonce,
                    reviewer=v.reviewer,
                    model=tier_models("T3")[v.reviewer.value],
                    verdict="CHANGES",
                    blocking=(Blocking(n=1, file="src/dummy/x.py", line=1, why="fix"),),
                    criteria=v.criteria,
                    notes=(),
                )
                for v in verdict
            )
        return verdict


def run_full_loop(
    product: Product,
    monkeypatch: pytest.MonkeyPatch,
    runners: dict[Vendor, AgentRunner],
    reviewer: RecordingReviewer,
    story_ids: Sequence[str] = ("D-1",),
) -> None:
    factory = make_factory_root(
        product.root, {PRODUCT: (product.repo, None)}, product.work_root
    )
    monkeypatch.setattr(story_module, "default_factory_root", lambda: factory)
    worktrees = product.worktrees()
    host = LocalPrHost(product.prs_dir)
    opener = StoryPrOpener(
        worktrees,
        host,
        ticket_url="https://example.invalid/tickets",
        remote_sha=worktree_head,
    )
    tickets = tuple(make_ticket(ticket_spec(s)) for s in story_ids)
    with FileJobStore(product.state_dir, PRODUCT) as jobs:
        RunLoop(
            project=PRODUCT,
            tickets=tickets,
            jobs=jobs,
            worktrees=worktrees,
            runners=runners,
            gates=PassingGates(),
            opener=opener,
            reviewer=cast("Any", reviewer),
            host=host,
            ledger=Ledger(product.root / "ledger" / "spend-P1.csv"),
            routing=ROUTING_PATH,
        ).run()


def committing(
    worktrees: GitWorktrees,
    log: AgentLog,
    builder_class: Callable[..., CommittingAgent],
) -> dict[Vendor, AgentRunner]:
    return {
        vendor: cast("AgentRunner", builder_class(vendor, worktrees, log))
        for vendor in (Vendor.CLAUDE, Vendor.CODEX)
    }


# ---- AC15: the worktree is reset before every review -----------------------------------


@pytest.mark.parametrize(
    "changes", [0, 1], ids=["first-review", "re-review-after-changes"]
)
def test_ac15_nothing_a_builder_left_is_present_when_the_reviewer_starts(
    changes: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    product = make_product(tmp_path / "product")
    add_ignores(product, "*.pyd\nbuild/\n.coverage\n")
    log = AgentLog(transcripts=product.root / "transcripts")
    reviewer = RecordingReviewer(changes=changes)
    worktrees = product.worktrees()

    run_full_loop(
        product,
        monkeypatch,
        committing(worktrees, log, LeavingBuilder),
        reviewer,
    )

    history = job_history(product, "D-1")
    assert history[-1].state is State.IN_QUEUE, [
        (r.state.value, r.reason) for r in history
    ]
    assert len(reviewer.seen) == changes + 1
    for files in reviewer.seen:
        for name in (*LEFTOVERS, ".coverage"):
            assert name not in files, f"{name} was there when the review started"
        assert "README.md" in files
        assert "src/dummy/d_1.py" in files
        assert ".venv/pyvenv.cfg" in files


# ---- AC14: a person moves a blocked story with a leftover cache back to READY ----------


def test_ac14_a_leftover_cache_does_not_block_a_story_moved_back_to_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    product = make_product(tmp_path / "product")
    add_ignores(product, ".coverage\n.coverage.*\n.ruff_cache/\n.pytest_cache/\n")
    log = AgentLog(transcripts=product.root / "transcripts")
    worktrees = product.worktrees()

    def blocking(
        jobs_worktrees: GitWorktrees, jobs: FileJobStore
    ) -> dict[Vendor, AgentRunner]:
        return {
            vendor: cast(
                "AgentRunner",
                SelfBlockingRunner(
                    jobs_worktrees, jobs, log, "test_writer", "Unexpected change to x"
                ),
            )
            for vendor in (Vendor.CLAUDE, Vendor.CODEX)
        }

    drive_loop(product, ("D-1",), blocking)
    history = job_history(product, "D-1")
    assert history[-1].state is State.BLOCKED
    tree = Path(cast("str", history[-1].worktree))
    for name in (
        ".coverage",
        ".coverage.h.1",
        ".ruff_cache/0.12.0/1",
        ".pytest_cache/v/a",
    ):
        write_text(tree / name, "leftover\n")
    with FileJobStore(product.state_dir, PRODUCT) as jobs:
        jobs.advance("D-1", State.READY, reason="checked by hand")

    run_full_loop(
        product,
        monkeypatch,
        committing(worktrees, log, CommittingAgent),
        RecordingReviewer(),
    )

    after = job_history(product, "D-1")
    reasons = [r.reason for r in after if r.state is State.BLOCKED]
    assert not [r for r in reasons if "Uncommitted" in r], reasons
    assert after[-1].state is State.IN_QUEUE, [(r.state.value, r.reason) for r in after]
