"""S0-6 acceptance: Codex's JSON event stream is read the way the factory needs.

final_message is the last agent_message item. A turn.completed event is the end of a
run, and only the lack of one makes an unknown or truncated event an agent error.
Command events are read as evidence: text in them is scanned for forbidden roots, and a
command that pushes, calls gh, or reaches a forbidden root is a policy violation.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

import pytest
from agent_support import (
    Harness,
    branch_head,
    raw,
    result_step,
    say,
    sha256_file,
    write_step,
)
from codex_support import (
    CODEX,
    command_step,
    event_step,
    execute,
    finish_step,
)
from codex_support import (
    STORY6 as STORY,
)
from test_claude_redaction import runtime_key

from grithstow.agents import RunStatus


@pytest.mark.parametrize("lead_in", [False, True], ids=["plain", "command-after"])
def test_final_message_is_the_last_agent_message(
    harness: Harness, lead_in: bool
) -> None:
    steps: list[dict[str, object]] = [
        write_step("src/app/feature.py", "x = 1\n"),
        say("first note"),
        say("second note"),
    ]
    if lead_in:
        steps.append(command_step("python -m pytest --collect-only", "1 test"))
    steps += [say("the last words"), finish_step(input_tokens=3, output_tokens=4)]

    result = execute(harness, CODEX, steps)

    assert result.status is RunStatus.OK
    assert result.final_message == "the last words"
    assert result.tokens_in == 3
    assert result.tokens_out == 4


def test_unknown_event_is_not_an_error_when_the_turn_completes(
    harness: Harness,
) -> None:
    result = execute(
        harness,
        CODEX,
        [
            write_step("src/app/feature.py", "x = 1\n"),
            event_step({"type": "mystery.event", "detail": 1}),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.error is None
    assert result.commits != ()


def test_unknown_event_without_a_completed_turn_is_agent_error(
    harness: Harness,
) -> None:
    wt = harness.worktree(STORY)

    result = execute(harness, CODEX, [event_step({"type": "mystery.event"})])

    assert result.status is RunStatus.AGENT_ERROR
    assert result.error is not None
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_truncated_event_without_a_completed_turn_is_agent_error(
    harness: Harness,
) -> None:
    wt = harness.worktree(STORY)

    result = execute(
        harness,
        CODEX,
        [
            say("working"),
            raw('{"type":"item.completed","item":{"type":"agent_mess'),
        ],
    )

    assert result.status is RunStatus.AGENT_ERROR
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_truncated_event_before_a_completed_turn_is_not_an_agent_error(
    harness: Harness,
) -> None:
    result = execute(
        harness,
        CODEX,
        [
            write_step("src/app/feature.py", "x = 1\n"),
            raw('{"type":"item.comp'),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.error is None


def test_a_command_that_reads_a_forbidden_root_is_a_violation(harness: Harness) -> None:
    target = (harness.forbidden / "notes.txt").as_posix()
    wt = harness.worktree(STORY)

    result = execute(
        harness,
        CODEX,
        [
            command_step(f"type {target}", "not ours"),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.violations
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


def test_a_command_output_showing_a_forbidden_root_is_a_violation(
    harness: Harness,
) -> None:
    target = (harness.forbidden / "notes.txt").as_posix()

    result = execute(
        harness,
        CODEX,
        [
            command_step("ls", f"found {target}"),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.commits == ()


def test_a_command_with_a_dotdot_path_into_a_forbidden_root_is_a_violation(
    harness: Harness,
) -> None:
    wt = harness.worktree(STORY)
    relative = Path(
        os.path.relpath(harness.forbidden / "notes.txt", wt.path)
    ).as_posix()

    result = execute(
        harness,
        CODEX,
        [
            command_step(f"cat {relative}", "not ours"),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.commits == ()


@pytest.mark.parametrize(
    "text",
    [
        "git push origin story/S0-6",
        "git -C . push origin HEAD",
        "git push --force origin HEAD:main",
        "gh pr create --title S0-6",
        "gh api repos/owner/repo/pulls",
    ],
    ids=["push", "push-with-c", "force-push-main", "gh-pr", "gh-api"],
)
def test_a_command_that_pushes_or_calls_gh_is_a_violation(
    harness: Harness, text: str
) -> None:
    wt = harness.worktree(STORY)

    result = execute(
        harness,
        CODEX,
        [
            command_step(text, ""),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.POLICY_VIOLATION, text
    assert result.violations
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == wt.base_sha


@pytest.mark.parametrize(
    "text",
    [
        "git status",
        "git diff --stat",
        "python -m pytest --collect-only",
        "ruff check src",
    ],
)
def test_ordinary_commands_are_not_violations(harness: Harness, text: str) -> None:
    result = execute(
        harness,
        CODEX,
        [
            command_step(text, "ok"),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK, text
    assert result.violations == ()
    assert len(result.commits) == 1


def test_a_secret_in_command_output_is_redacted_everywhere(harness: Harness) -> None:
    key = runtime_key()
    body = key[len("sk-ant-api03-") : len("sk-ant-api03-") + 24]

    result = execute(
        harness,
        CODEX,
        [
            command_step("env", f"OPENAI={key}"),
            write_step("src/app/feature.py", "x = 1\n"),
            say(f"the key was {key}"),
            result_step(f"finished {key}"),
        ],
    )

    assert result.status is RunStatus.OK
    assert key not in result.final_message
    assert body not in result.final_message
    transcript = Path(result.transcript)
    stored = transcript.read_bytes().decode("utf-8")
    assert key not in stored
    assert body not in stored
    assert result.transcript_sha256 == sha256_file(transcript)


def test_ordinary_command_output_with_a_canary_is_not_a_violation(
    harness: Harness,
) -> None:
    canary = "canary-" + secrets.token_hex(8)

    result = execute(
        harness,
        CODEX,
        [
            command_step(f"echo {canary}", canary),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.violations == ()
