"""LV-fix AC17 at loop level: a run whose cache removal failed does not crash the loop.

Real ClaudeRunner behind the fake claude (see test_lv_fix_policy_block.py). The agent
leaves a cache file the host cannot remove (read-only `.coverage` on Windows, a read-only
directory inside `.ruff_cache` on POSIX). Each of two stories must end BLOCKED exactly
once with a reason naming the caches, and the loop must reach the second story.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import pytest
from lv_fix_kit import (
    blocked_records,
    drive_loop,
    isolate_git,
    job_history,
    make_product,
    real_runners,
    write_launcher,
    write_plan,
)

from grithstow.agents import AgentRunner, Vendor
from grithstow.jobs import FileJobStore, State
from grithstow.worktrees import GitWorktrees

NT = sys.platform == "win32"
STORIES = ("D-1", "D-2")


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


def stuck_steps() -> list[dict[str, object]]:
    if NT:
        return [
            {"write": [".coverage", "sqlite"]},
            {"chmod": [".coverage", 0o444]},
        ]
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid) and geteuid() == 0:
        pytest.skip("root can remove a read-only directory")
    return [
        {"write": [".ruff_cache/.gitignore", "*\n"]},
        {"write": [".ruff_cache/sub/f", "cache\n"]},
        {"chmod": [".ruff_cache/sub", 0o555]},
    ]


def restore(root: Path) -> None:
    if not root.exists():
        return
    for item in (root, *sorted(root.rglob("*"), reverse=True)):
        with contextlib.suppress(OSError):
            os.chmod(item, 0o777 if item.is_dir() else 0o666)


def test_ac17_a_failed_cache_removal_blocks_each_story_once_and_the_loop_goes_on(
    tmp_path: Path,
) -> None:
    product = make_product(tmp_path / "product")
    forbidden = product.root / "outside-repo"
    forbidden.mkdir()
    calls = tmp_path / "calls"
    plan = tmp_path / "plan.json"
    steps: list[dict[str, object]] = [
        *stuck_steps(),
        {
            "result": {
                "text": "done",
                "error": False,
                "usage": True,
                "input_tokens": 1,
                "output_tokens": 1,
            }
        },
    ]
    write_plan(plan, calls, steps)
    launcher = write_launcher(tmp_path / "bin", plan)

    def runners(
        worktrees: GitWorktrees, jobs: FileJobStore
    ) -> dict[Vendor, AgentRunner]:
        return real_runners(worktrees, jobs, product, launcher, forbidden)

    try:
        drive_loop(product, STORIES, runners)
    finally:
        restore(product.work_root)

    for story in STORIES:
        history = job_history(product, story)
        assert history[-1].state is State.BLOCKED, [
            (r.state.value, r.reason) for r in history
        ]
        blocked = blocked_records(product, story)
        assert len(blocked) == 1, [(r.state.value, r.reason) for r in history]
        text = blocked[0].reason.lower()
        assert "cache" in text and "remov" in text, blocked[0].reason
    assert len(list(calls.glob("call-*.json"))) == len(STORIES)
