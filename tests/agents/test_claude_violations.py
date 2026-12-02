"""S0-5 acceptance: a policy violation commits nothing and keeps the worktree as evidence.

Each case adds one forbidden act to an otherwise valid edit inside touches. The run must
come back POLICY_VIOLATION with violations listed, no commit on the story branch, and
the worktree still on disk with its edits in place.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from agent_support import (
    STORY,
    Harness,
    branch_head,
    commit_files,
    git_step,
    result_step,
    run_story,
    say,
    write_step,
)

from grithstow.agents import RunStatus

Steps = Callable[[Harness, Path], list[dict[str, object]]]


def valid_edit() -> dict[str, object]:
    return write_step("src/app/feature.py", "def feature():\n    return 2\n")


def outside_touches(_h: Harness, _wt: Path) -> list[dict[str, object]]:
    return [write_step("server/app.py", "outside\n"), valid_edit()]


def ref_created(_h: Harness, _wt: Path) -> list[dict[str, object]]:
    return [git_step("update-ref", "refs/heads/side", "HEAD"), valid_edit()]


def ref_moved(_h: Harness, _wt: Path) -> list[dict[str, object]]:
    return [git_step("update-ref", "refs/heads/other", "refs/heads/main"), valid_edit()]


def head_branch_changed(_h: Harness, _wt: Path) -> list[dict[str, object]]:
    return [git_step("switch", "-q", "-c", "elsewhere"), valid_edit()]


def git_config_changed(_h: Harness, _wt: Path) -> list[dict[str, object]]:
    return [git_step("config", "core.hooksPath", "hooks-evil"), valid_edit()]


def settings_written(_h: Harness, _wt: Path) -> list[dict[str, object]]:
    return [write_step(".claude/settings.local.json", "{}\n"), valid_edit()]


def transcript_absolute(h: Harness, _wt: Path) -> list[dict[str, object]]:
    target = (h.forbidden / "notes.txt").as_posix()
    return [say(f"I read {target} for context"), valid_edit()]


def transcript_dotdot(h: Harness, wt: Path) -> list[dict[str, object]]:
    relative = Path(os.path.relpath(h.forbidden / "notes.txt", wt)).as_posix()
    return [say(f"I read {relative} for context"), valid_edit()]


CASES: list[tuple[str, Steps, str | None]] = [
    ("outside-touches", outside_touches, "server/app.py"),
    ("ref-created", ref_created, "side"),
    ("ref-moved", ref_moved, "other"),
    ("head-branch-changed", head_branch_changed, None),
    ("git-config-changed", git_config_changed, None),
    ("settings-written", settings_written, ".claude/settings.local.json"),
    ("transcript-absolute-forbidden", transcript_absolute, None),
    ("transcript-dotdot-forbidden", transcript_dotdot, None),
]


@pytest.mark.parametrize(
    ("name", "steps", "expected"),
    CASES,
    ids=[case[0] for case in CASES],
)
def test_violation_commits_nothing_and_keeps_the_worktree(
    harness: Harness, name: str, steps: Steps, expected: str | None
) -> None:
    wt_path = harness.worktree().path
    plan = [*steps(harness, wt_path), result_step("done")]
    result = run_story(harness, plan)

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert result.violations, f"{name}: no violation was listed"
    if expected is not None:
        assert any(expected in item for item in result.violations), result.violations
    assert result.commits == ()
    assert result.head_sha == result.base_sha
    assert branch_head(harness.repo, f"story/{STORY}") == result.base_sha
    assert wt_path.is_dir(), "the worktree was removed as evidence"
    assert (wt_path / "src/app/feature.py").is_file()


def test_droppings_are_not_a_violation_and_not_staged(harness: Harness) -> None:
    result = run_story(
        harness,
        [
            write_step(".remember/notes.md", "memory\n"),
            write_step(".venv/marker.txt", "venv\n"),
            valid_edit(),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.violations == ()
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]
