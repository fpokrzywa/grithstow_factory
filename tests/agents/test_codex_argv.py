"""S0-6 acceptance: the Codex argv follows the factory rules exactly.

The form is docs/contracts/run.md's and tools/lanes/codex.sh's: exec, the user's config
ignored, an ephemeral session, JSON events, the sandbox for the mode, -C the worktree,
-m the model, an effort only at T4 or when the spec sets one, the elevated sandbox on
Windows, and the prompt on stdin. Nothing may widen the sandbox, the network, the search
tool or the writable roots.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from agent_support import Harness, make_harness, value_after
from codex_support import (
    CODEX,
    PROMPT6,
    STORY6,
    TIER_MODELS,
    Mode,
    Role,
    Tier,
    codex_argv,
    make_runner,
    spec_for,
    with_worktree_placeholder,
)

from grithstow.agents import RunStatus

SANDBOX_FOR_MODE: dict[str, str] = {"edit": "workspace-write", "read_only": "read-only"}
ALLOWED_SANDBOXES = frozenset({"workspace-write", "read-only"})
FORBIDDEN_TOKENS = frozenset(
    {
        "--add-dir",
        "--yolo",
        "--full-auto",
        "--search",
        "--profile",
        "-p",
        "--config",
        "--oss",
        "--cd",
        "--skip-git-repo-check",
    }
)
FORBIDDEN_FRAGMENTS = (
    "dangerously",
    "danger-full-access",
    "bypass",
    "yolo",
    "network_access",
    "sandbox_workspace_write",
    "web_search",
    "gitdir",
    "git-dir",
    ".git",
)
ALLOWED_C_VALUES = ("model_reasoning_effort=", 'windows.sandbox="elevated"')


def c_values(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, token in enumerate(argv[:-1]) if token == "-c"]


def tokens_except_worktree(argv: list[str]) -> list[str]:
    """Every token but the value of -C, which is the worktree's own path."""
    return [token for i, token in enumerate(argv) if i == 0 or argv[i - 1] != "-C"]


def expected_argv(
    *, tier: str, mode: str, effort: str | None, worktree_token: str
) -> list[str]:
    expected = [
        "exec",
        "--ignore-user-config",
        "--ignore-rules",  # no user or project execpolicy rules (review 1, B1)
        "--ephemeral",
        "--json",
        "--sandbox",
        SANDBOX_FOR_MODE[mode],
        "-C",
        worktree_token,
        "-m",
        TIER_MODELS[tier],
    ]
    resolved = effort if effort is not None else ("high" if tier == "T4" else None)
    if resolved is not None:
        expected += ["-c", f"model_reasoning_effort={resolved}"]
    if sys.platform == "win32":
        expected += ["-c", 'windows.sandbox="elevated"']
    expected.append("-")
    return expected


@pytest.mark.parametrize(
    ("tier", "mode", "role", "effort"),
    [
        ("T3", "edit", "builder", None),
        ("T2", "edit", "builder", None),
        ("T4", "edit", "builder", None),
        ("T3", "read_only", "reviewer", None),
        ("T4", "read_only", "reviewer", None),
        ("T3", "edit", "builder", "low"),
        ("T2", "read_only", "reviewer", "medium"),
    ],
    ids=[
        "t3-edit",
        "t2-edit",
        "t4-edit-high",
        "t3-review",
        "t4-review-high",
        "t3-explicit-low",
        "t2-review-explicit-medium",
    ],
)
def test_argv_is_exactly_the_factory_form(
    harness: Harness,
    tier: Tier,
    mode: Mode,
    role: Role,
    effort: str | None,
) -> None:
    argv, worktree = codex_argv(harness, tier=tier, mode=mode, role=role, effort=effort)

    normalised = with_worktree_placeholder(argv, worktree)
    assert normalised == expected_argv(
        tier=tier, mode=mode, effort=effort, worktree_token="<worktree>"
    )


def test_edit_runs_workspace_write_and_review_runs_read_only(harness: Harness) -> None:
    edit_argv, _ = codex_argv(harness, mode="edit")
    review_argv, _ = codex_argv(
        make_harness(_fresh_folder(harness)), mode="read_only", role="reviewer"
    )

    assert value_after(edit_argv, "--sandbox") == "workspace-write"
    assert value_after(review_argv, "--sandbox") == "read-only"


@pytest.mark.parametrize(
    ("mode", "role"), [("edit", "builder"), ("read_only", "reviewer")]
)
def test_danger_full_access_is_never_passed(
    harness: Harness, mode: Mode, role: Role
) -> None:
    argv, _ = codex_argv(harness, mode=mode, role=role)

    sandbox = value_after(argv, "--sandbox")
    assert sandbox in ALLOWED_SANDBOXES
    assert sandbox != "danger-full-access"
    # The worktree path is named after this test by pytest, so it is left out here.
    worktree = value_after(argv, "-C")
    assert not any("danger" in token.lower() for token in argv if token != worktree)


@pytest.mark.parametrize("tier", ["T2", "T3", "T4"])
def test_model_is_always_passed_explicitly_with_m(harness: Harness, tier: Tier) -> None:
    argv, _ = codex_argv(harness, tier=tier)

    assert argv.count("-m") == 1
    assert value_after(argv, "-m") == TIER_MODELS[tier]


@pytest.mark.parametrize(
    ("tier", "effort", "expected"),
    [
        ("T2", None, None),
        ("T3", None, None),
        ("T4", None, "high"),
        ("T3", "low", "low"),
        ("T2", "xhigh", "xhigh"),
    ],
    ids=["t2-none", "t3-none", "t4-none-is-high", "t3-explicit", "t2-explicit"],
)
def test_effort_is_passed_only_at_t4_or_when_the_spec_sets_it(
    harness: Harness, tier: Tier, effort: str | None, expected: str | None
) -> None:
    argv, _ = codex_argv(harness, tier=tier, effort=effort)

    efforts = [value for value in c_values(argv) if value.startswith("model_reasoning")]
    if expected is None:
        assert efforts == []
        assert not any("reasoning" in token for token in argv)
    else:
        assert efforts == [f"model_reasoning_effort={expected}"]


def test_no_widening_flag_or_config_override_is_passed(harness: Harness) -> None:
    argv, _ = codex_argv(harness, tier="T4", effort="high")

    for token in tokens_except_worktree(argv):
        lowered = token.lower()
        assert token not in FORBIDDEN_TOKENS, f"{token} widens the run"
        for fragment in FORBIDDEN_FRAGMENTS:
            assert fragment not in lowered, f"{fragment} in {token}"
    for value in c_values(argv):
        assert value.startswith(ALLOWED_C_VALUES), f"-c {value} widens the run"


def test_no_writable_root_is_added_and_the_worktree_is_the_only_root(
    harness: Harness,
) -> None:
    argv, worktree = codex_argv(harness, mode="edit")

    assert "--add-dir" not in argv
    assert Path(value_after(argv, "-C")).resolve() == worktree.resolve()
    assert argv.count("-C") == 1


def test_prompt_is_on_stdin_and_argv_ends_with_dash(harness: Harness) -> None:
    argv, _ = codex_argv(harness)

    assert argv[-1] == "-"
    assert all(PROMPT6 not in token for token in argv)
    call = harness.calls()[0]
    assert PROMPT6 in str(call["stdin"])


def test_a_codex_run_with_a_completed_turn_reports_a_normal_status(
    harness: Harness,
) -> None:
    wt = harness.worktree(STORY6)
    harness.set_plan(
        [
            {
                "result": {
                    "text": "done",
                    "error": False,
                    "usage": True,
                    "input_tokens": 1,
                    "output_tokens": 1,
                }
            }
        ]
    )

    result = make_runner(CODEX, harness).run(spec_for(CODEX), wt, PROMPT6)

    assert result.status is RunStatus.NO_CHANGE
    assert len(harness.calls()) == 1


def _fresh_folder(harness: Harness) -> Path:
    """A new, empty folder under the test's own root, for a second checkout."""
    folder = harness.root / "second"
    folder.mkdir()
    return folder
