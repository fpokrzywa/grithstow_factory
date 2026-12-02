"""S0-1 criterion 5 (Codex lane): tools/lanes/codex.sh argv, with a fake `codex` on PATH.

The prompt travels on stdin, never argv (docs/contracts/run.md). Tier comes from
GRITHSTOW_TIER; the model is always passed with an explicit -m from config/routing.yaml.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from repo_support import (
    CODEX_LANE,
    FakeCodex,
    Repo,
    assert_not_wider,
    lane_env,
    routing_model,
    run_bash,
    value_after,
)

MARKER = "S0-1-TICKET-MARKER-42"


@pytest.fixture
def ticket_file(tmp_path: Path) -> Path:
    path = tmp_path / "ticket.md"
    path.write_text(f"# Ticket S0-1\n\n{MARKER}\n", encoding="utf-8")
    return path


def run_codex_lane(
    fake: FakeCodex, worktree: Path, ticket: Path, tier: str
) -> CompletedProcess[str]:
    assert CODEX_LANE.is_file(), "tools/lanes/codex.sh is not built yet"
    return run_bash(
        CODEX_LANE,
        [str(worktree), str(ticket)],
        env=lane_env(fake, {"GRITHSTOW_TIER": tier}),
    )


def only_call(fake: FakeCodex, proc: CompletedProcess[str]) -> tuple[list[str], str]:
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = fake.calls()
    assert len(calls) == 1, f"expected one codex call, got {len(calls)}"
    return calls[0]


def test_t3_runs_exec_in_workspace_write_inside_the_worktree(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    ticket_file: Path,
) -> None:
    worktree = new_repo("codex-t3").path

    proc = run_codex_lane(fake_codex, worktree, ticket_file, "T3")

    argv, _ = only_call(fake_codex, proc)
    assert "exec" in argv
    assert value_after(argv, "--sandbox") == "workspace-write"
    assert value_after(argv, "-C") == str(worktree)
    assert value_after(argv, "-m") == routing_model("T3", "codex")


def test_t4_adds_high_reasoning_effort_and_its_own_model(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    ticket_file: Path,
) -> None:
    worktree = new_repo("codex-t4").path

    proc = run_codex_lane(fake_codex, worktree, ticket_file, "T4")

    argv, _ = only_call(fake_codex, proc)
    assert "model_reasoning_effort=high" in argv
    assert value_after(argv, "-m") == routing_model("T4", "codex")
    assert value_after(argv, "--sandbox") == "workspace-write"
    assert value_after(argv, "-C") == str(worktree)


def test_t3_does_not_raise_reasoning_effort(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    ticket_file: Path,
) -> None:
    worktree = new_repo("codex-t3-effort").path

    proc = run_codex_lane(fake_codex, worktree, ticket_file, "T3")

    argv, _ = only_call(fake_codex, proc)
    assert "model_reasoning_effort=high" not in argv


@pytest.mark.parametrize("tier", ["T3", "T4"])
def test_never_a_wider_sandbox(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    ticket_file: Path,
    tier: str,
) -> None:
    worktree = new_repo(f"codex-wide-{tier}").path

    proc = run_codex_lane(fake_codex, worktree, ticket_file, tier)

    argv, _ = only_call(fake_codex, proc)
    assert_not_wider(argv)
    assert value_after(argv, "--sandbox") in {"workspace-write", "read-only"}


@pytest.mark.parametrize("tier", ["T3", "T4"])
def test_prompt_travels_on_stdin_not_argv(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    ticket_file: Path,
    tier: str,
) -> None:
    worktree = new_repo(f"codex-stdin-{tier}").path

    proc = run_codex_lane(fake_codex, worktree, ticket_file, tier)

    argv, stdin_text = only_call(fake_codex, proc)
    assert MARKER in stdin_text
    assert not any(MARKER in arg for arg in argv)
