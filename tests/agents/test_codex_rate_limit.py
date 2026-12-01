"""P1-fix S6-N2: Codex's usage-limit text is found wherever Codex puts it.

CodexRunner gives RATE_LIMITED when the usage-limit wording is in a turn.failed error, in a
top-level {"type": "error"} event, or only on stderr, as ClaudeRunner does. Any other
failure stays AGENT_ERROR, and a run that completed is not a rate limit. The fake codex
here is its own small script (fake_codex.py cannot write stderr): it prints the lines of
its plan, writes its stderr text and exits with the plan's code. Helpers: codex_support.py.

Assumption: the text rule is the one ClaudeRunner uses (rate limit, usage limit, session
limit, 429, ignoring case), on a failing run (exit code not 0).
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

import pytest
from agent_support import Harness, branch_head
from codex_support import CODEX, STORY6, make_runner, spec_for
from codex_support import PROMPT6 as PROMPT

from grithstow.agents import RunStatus

SCRIPT = """\
import json
import sys

plan = json.load(open(sys.argv[1], encoding="utf-8"))
sys.stdin.read()
for line in plan["stdout"]:
    sys.stdout.write(line + "\\n")
sys.stdout.flush()
sys.stderr.write(plan["stderr"])
sys.stderr.flush()
sys.exit(plan["exit"])
"""
LIMIT = "You've hit your usage limit. Try again later."
STARTED = [
    {"type": "thread.started", "thread_id": "t"},
    {"type": "turn.started"},
]


def launcher(h: Harness, plan: dict[str, object]) -> Path:
    folder = h.root / "limit-bin"
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "limit_codex.py"
    script.write_text(SCRIPT, encoding="utf-8", newline="\n")
    plan_path = folder / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    python = sys.executable
    if os.name == "nt":
        program = folder / "codex.cmd"
        text = (
            "@echo off\r\n"
            f'"{python}" -I "{script}" "{plan_path}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
        )
        program.write_bytes(text.encode("utf-8"))
    else:
        program = folder / "codex"
        text = (
            "#!/bin/sh\n"
            f"exec {shlex.quote(python)} -I {shlex.quote(str(script))} "
            f'{shlex.quote(str(plan_path))} "$@"\n'
        )
        program.write_bytes(text.encode("utf-8"))
        os.chmod(program, 0o755)
    return program


def run_with(
    h: Harness,
    events: list[dict[str, object]],
    *,
    stderr: str = "",
    exit_code: int = 1,
) -> RunStatus:
    wt = h.worktree(STORY6)
    plan: dict[str, object] = {
        "stdout": [json.dumps(item) for item in [*STARTED, *events]],
        "stderr": stderr,
        "exit": exit_code,
    }
    runner = make_runner(CODEX, h, program=launcher(h, plan))
    result = runner.run(spec_for(CODEX), wt, PROMPT)
    assert result.commits == ()
    assert branch_head(h.repo, f"story/{STORY6}") == wt.base_sha
    return result.status


def error_event(text: str) -> dict[str, object]:
    return {"type": "error", "message": text}


def failed_event(text: str) -> dict[str, object]:
    return {"type": "turn.failed", "error": {"message": text}}


PHRASES = [
    LIMIT,
    "Rate limit exceeded, slow down",
    "Your session limit was reached",
    "HTTP 429 from the server",
]


# ---- the new places ---------------------------------------------------------------------


@pytest.mark.parametrize("text", PHRASES)
def test_a_top_level_error_event_alone_is_rate_limited(
    harness: Harness, text: str
) -> None:
    assert run_with(harness, [error_event(text)]) is RunStatus.RATE_LIMITED


@pytest.mark.parametrize("text", PHRASES)
def test_a_top_level_error_then_a_plain_turn_failed_is_rate_limited(
    harness: Harness, text: str
) -> None:
    events = [error_event(text), failed_event("The request failed.")]
    assert run_with(harness, events) is RunStatus.RATE_LIMITED


@pytest.mark.parametrize("text", PHRASES)
def test_stderr_alone_is_rate_limited(harness: Harness, text: str) -> None:
    assert run_with(harness, [], stderr=text + "\n") is RunStatus.RATE_LIMITED


def test_stderr_with_a_plain_turn_failed_is_rate_limited(harness: Harness) -> None:
    status = run_with(harness, [failed_event("Failed.")], stderr=LIMIT + "\n")
    assert status is RunStatus.RATE_LIMITED


# ---- controls: the old place, and what stays an error ---------------------------------


def test_a_turn_failed_error_is_still_rate_limited(harness: Harness) -> None:
    assert run_with(harness, [failed_event(LIMIT)]) is RunStatus.RATE_LIMITED


def test_another_top_level_error_is_an_agent_error(harness: Harness) -> None:
    status = run_with(harness, [error_event("The model is unavailable.")])
    assert status is RunStatus.AGENT_ERROR


def test_other_stderr_is_an_agent_error(harness: Harness) -> None:
    status = run_with(harness, [], stderr="Segmentation fault\n")
    assert status is RunStatus.AGENT_ERROR


def test_an_error_event_and_stderr_without_the_wording_is_an_agent_error(
    harness: Harness,
) -> None:
    events = [error_event("Network down."), failed_event("Network down.")]
    assert run_with(harness, events, stderr="retrying\n") is RunStatus.AGENT_ERROR


def test_a_completed_run_with_the_wording_on_stderr_is_not_rate_limited(
    harness: Harness,
) -> None:
    done: list[dict[str, object]] = [
        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}
    ]
    status = run_with(
        harness, done, stderr="usage limit is 80 percent used\n", exit_code=0
    )
    assert status is not RunStatus.RATE_LIMITED
