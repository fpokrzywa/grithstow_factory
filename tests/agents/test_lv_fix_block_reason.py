"""LV-fix acceptance AC5: the BLOCKED reason of a policy violation names the rule.

It is redacted and at most 300 characters. The runner writes it when it blocks the job.
"""

from __future__ import annotations

import secrets
import string

import pytest
from agent_support import (
    PROJECT,
    STORY,
    Harness,
    result_step,
    run_story,
    say,
    write_step,
)

from grithstow.agents import RunStatus
from grithstow.jobs import FileJobStore, State

LIMIT = 300


def blocked_reason(h: Harness) -> str:
    """The reason of the one record that moved the job into BLOCKED."""
    with FileJobStore(h.state_dir, PROJECT) as store:
        history = store.history(STORY)
    entries = [
        record
        for index, record in enumerate(history)
        if record.state is State.BLOCKED
        and (index == 0 or history[index - 1].state is not State.BLOCKED)
    ]
    assert len(entries) == 1, [(r.state.value, r.reason) for r in history]
    return entries[0].reason


def runtime_key() -> str:
    alphabet = string.ascii_letters + string.digits + "_-"
    body = "".join(secrets.choice(alphabet) for _ in range(40))
    return "sk-" + "ant-api03-" + body + "AA"


def test_ac5_an_unexpected_file_is_named_in_the_blocked_reason(
    harness: Harness,
) -> None:
    result = run_story(
        harness, [write_step("build/x", "artifact\n"), result_step("done")]
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    reason = blocked_reason(harness)
    assert "Unexpected change to" in reason
    assert "build/x" in reason
    assert len(reason) <= LIMIT


def test_ac5_a_changed_protected_file_is_named(harness: Harness) -> None:
    run_story(
        harness,
        [write_step(".claude/settings.local.json", "{}\n"), result_step("done")],
    )

    reason = blocked_reason(harness)
    assert "settings.local.json" in reason
    assert len(reason) <= LIMIT


def test_ac5_a_forbidden_path_in_the_transcript_is_named_as_forbidden(
    harness: Harness,
) -> None:
    target = (harness.forbidden / "notes.txt").as_posix()

    run_story(harness, [say(f"I read {target}"), result_step("done")])

    reason = blocked_reason(harness)
    assert "forbidden" in reason.lower()
    assert target not in reason
    assert len(reason) <= LIMIT


def test_ac5_many_violations_keep_the_reason_short(harness: Harness) -> None:
    steps = [write_step(f"build/{'n' * 40}-{i:02d}.txt", "x\n") for i in range(30)]

    result = run_story(harness, [*steps, result_step("done")])

    assert len(result.violations) >= 30
    reason = blocked_reason(harness)
    assert "Unexpected change to" in reason
    assert 0 < len(reason) <= LIMIT


@pytest.mark.parametrize("where", ["file-name"])
def test_ac5_a_secret_shaped_value_never_reaches_the_reason(
    harness: Harness, where: str
) -> None:
    key = runtime_key()
    body = key[len("sk-ant-api03-") : len("sk-ant-api03-") + 24]

    run_story(harness, [write_step(f"build/{key}.txt", "x\n"), result_step("done")])

    reason = blocked_reason(harness)
    assert "Unexpected change to" in reason
    assert key not in reason
    assert body not in reason
    assert reason.strip()
    assert len(reason) <= LIMIT
