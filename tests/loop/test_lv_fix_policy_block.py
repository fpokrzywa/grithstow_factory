"""LV-fix acceptance AC4 (and AC5 through the loop): a policy violation the runner already
blocked must not crash the loop.

runner.py blocks the job itself (reason "The agent violated run policy." today) before it
returns POLICY_VIOLATION. The loop then used to advance the stale record to BLOCKED again
and the job store refused (blocked to blocked). Here the loop must

- not raise,
- leave exactly one BLOCKED record for the event, and
- go on with the next ticket of the same invocation.

Two layers: a fake runner that blocks through the job store as runner.py does, and the
real ClaudeRunner behind a fake `claude` for each place runner.py blocks (an unexpected
file or changed repository metadata, a forbidden path in the transcript, a forbidden path
on stderr, and recovery after a crash).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from loop_kit import write_text
from lv_fix_kit import (
    STDERR_PRELUDE,
    AgentLog,
    Product,
    SelfBlockingRunner,
    blocked_records,
    drive_loop,
    isolate_git,
    job_history,
    make_product,
    position_in_writing_tests,
    real_runners,
    write_launcher,
    write_plan,
)

from grithstow.agents import AgentRunner, Vendor
from grithstow.jobs import FileJobStore, State
from grithstow.worktrees import GitWorktrees

STORIES = ("D-1", "D-2")
REASON = "Unexpected change to server/app.py"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


def assert_each_story_has_one_block(product: Product, stories: Sequence[str]) -> None:
    for story in stories:
        history = job_history(product, story)
        assert history, f"{story} has no job"
        assert history[-1].state is State.BLOCKED, [
            (r.state.value, r.reason) for r in history
        ]
        blocked = blocked_records(product, story)
        assert len(blocked) == 1, [(r.state.value, r.reason) for r in history]
        assert 0 < len(blocked[0].reason) <= 300


# ---- a fake runner that blocks the job itself, as runner.py does -------------------


@pytest.mark.parametrize("role", ["test_writer", "builder"])
def test_ac4_a_job_the_runner_already_blocked_is_not_blocked_twice(
    role: str, tmp_path: Path
) -> None:
    product = make_product(tmp_path / "product")
    log = AgentLog(transcripts=product.root / "transcripts")

    def runners(
        worktrees: GitWorktrees, jobs: FileJobStore
    ) -> dict[Vendor, AgentRunner]:
        return {
            vendor: SelfBlockingRunner(worktrees, jobs, log, role, REASON)
            for vendor in (Vendor.CLAUDE, Vendor.CODEX)
        }

    drive_loop(product, STORIES, runners)

    assert_each_story_has_one_block(product, STORIES)
    seen = {story for _vendor, kind, story in log.runs if kind == role}
    assert seen == set(STORIES), "the loop did not go on to the next ticket"
    for story in STORIES:
        assert REASON in blocked_records(product, story)[0].reason


# ---- the real runner behind a fake claude, one case per place runner.py blocks -----


class Case:
    def __init__(
        self,
        name: str,
        steps: list[dict[str, object]],
        *,
        words: tuple[str, ...],
        stderr: bool = False,
        recovery: bool = False,
    ) -> None:
        self.name = name
        self.steps = steps
        self.words = words
        self.stderr = stderr
        self.recovery = recovery


def result_line() -> dict[str, object]:
    return {
        "result": {
            "text": "done",
            "error": False,
            "usage": True,
            "input_tokens": 1,
            "output_tokens": 1,
        }
    }


def forbidden_file(product: Product) -> Path:
    return product.root / "outside-repo" / "notes.txt"


CASES: list[Callable[[Product], Case]] = [
    lambda _p: Case(
        "unexpected-file",
        [{"write": ["server/app.py", "outside\n"]}, result_line()],
        words=("Unexpected change to", "server/app.py"),
    ),
    lambda _p: Case(
        "repository-metadata",
        [{"write": [".claude/settings.local.json", "{}\n"]}, result_line()],
        words=("settings.local.json",),
    ),
    lambda p: Case(
        "transcript-forbidden-path",
        [{"say": f"I read {forbidden_file(p).as_posix()}"}, result_line()],
        words=("forbidden",),
    ),
    lambda _p: Case(
        "stderr-forbidden-path", [result_line()], words=("forbidden",), stderr=True
    ),
    lambda _p: Case(
        "recovery-after-a-crash",
        [{"write": ["server/app.py", "outside\n"]}, result_line()],
        words=(),
        recovery=True,
    ),
]
CASE_IDS = [
    "unexpected-file",
    "repository-metadata",
    "transcript-forbidden-path",
    "stderr-forbidden-path",
    "recovery-after-a-crash",
]


@pytest.mark.parametrize("make_case", CASES, ids=CASE_IDS)
def test_ac4_the_real_runner_block_does_not_crash_the_loop(
    make_case: Callable[[Product], Case], tmp_path: Path
) -> None:
    product = make_product(tmp_path / "product")
    case = make_case(product)
    forbidden = forbidden_file(product).parent
    write_text(forbidden_file(product), "not ours\n")
    calls_dir = tmp_path / "calls"
    plan = tmp_path / "plan.json"
    write_plan(plan, calls_dir, case.steps)
    prelude: list[str] | None = None
    if case.stderr:
        script = write_text(tmp_path / "prelude.py", STDERR_PRELUDE)
        prelude = [str(script), forbidden_file(product).as_posix()]
    launcher = write_launcher(tmp_path / "bin", plan, prelude)

    def runners(
        worktrees: GitWorktrees, jobs: FileJobStore
    ) -> dict[Vendor, AgentRunner]:
        return real_runners(worktrees, jobs, product, launcher, forbidden)

    def crash(worktrees: GitWorktrees, jobs: FileJobStore) -> None:
        position_in_writing_tests(product, worktrees, jobs, STORIES[0])

    drive_loop(product, STORIES, runners, prepare=crash if case.recovery else None)

    assert_each_story_has_one_block(product, STORIES)
    launched = len(list(calls_dir.glob("call-*.json")))
    # a recovery block starts no child for the crashed story
    assert launched == (len(STORIES) - 1 if case.recovery else len(STORIES))
    for story in STORIES:
        reason = blocked_records(product, story)[0].reason
        if case.recovery and story == STORIES[0]:
            continue
        for word in case.words:
            assert word.lower() in reason.lower(), reason


def test_ac4_a_later_run_over_the_blocked_stories_changes_nothing(
    tmp_path: Path,
) -> None:
    product = make_product(tmp_path / "product")
    log = AgentLog(transcripts=product.root / "transcripts")

    def runners(
        worktrees: GitWorktrees, jobs: FileJobStore
    ) -> dict[Vendor, AgentRunner]:
        return {
            vendor: SelfBlockingRunner(worktrees, jobs, log, "test_writer", REASON)
            for vendor in (Vendor.CLAUDE, Vendor.CODEX)
        }

    drive_loop(product, STORIES, runners)
    before = {story: len(job_history(product, story)) for story in STORIES}
    runs = len(log.runs)
    drive_loop(product, STORIES, runners)

    assert {story: len(job_history(product, story)) for story in STORIES} == before
    assert len(log.runs) == runs
