"""LR-fix acceptance (S5-N5): every Claude child runs restricted, without session persistence.

Edit mode and read-only (review) mode both pass --restricted and --no-session-persistence.
The flags already in place stay, and no permission-bypass flag appears. The argv is the
one the fake claude recorded, read the same way test_claude_success.py reads it.
"""

from __future__ import annotations

from typing import Literal

import pytest
from agent_support import (
    Harness,
    Step,
    argv_of,
    result_step,
    run_story,
    value_after,
    write_step,
)


@pytest.mark.parametrize(
    ("mode", "role"),
    [("edit", "builder"), ("read_only", "reviewer")],
    ids=["edit", "read-only"],
)
def test_child_runs_restricted_without_session_persistence(
    harness: Harness,
    mode: Literal["edit", "read_only"],
    role: Literal["builder", "reviewer"],
) -> None:
    steps: list[Step] = (
        [write_step("src/app/feature.py", "x = 1\n"), result_step("done")]
        if mode == "edit"
        else [result_step("reviewed; nothing to change")]
    )
    run_story(harness, steps, mode=mode, role=role)

    calls = harness.calls()
    assert len(calls) == 1
    argv = argv_of(calls[0])

    assert "--restricted" in argv
    assert "--no-session-persistence" in argv

    assert "-p" in argv
    assert value_after(argv, "--tools").strip()
    assert value_after(argv, "--setting-sources") == ""
    assert "--strict-mcp-config" in argv

    assert "--dangerously-skip-permissions" not in argv
    assert not any("bypassPermissions" in arg for arg in argv)
