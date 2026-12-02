"""LV-fix AC17: a failed removal of the tool caches blocks the run; it never hides the rest.

The agent leaves a cache file the host cannot delete: a read-only `.coverage` on Windows,
a read-only directory holding a file inside `.ruff_cache` on POSIX. The run must come back
POLICY_VIOLATION with one BLOCKED record whose reason says the tool caches could not be
removed, any transcript violation of the same run must still be found, and the transcript
must still be stored.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from agent_support import PROJECT, Harness, Step, result_step, say, write_step
from codex_support import (
    CLAUDE,
    CODEX,
    FAKE_CODEX,
    PROFILE_IDS,
    PROFILES,
    PROMPT6,
    STORY6,
    Profile,
    command_step,
    make_runner,
    spec_for,
)

from grithstow.agents import RunResult, RunStatus
from grithstow.jobs import FileJobStore, State

NT = sys.platform == "win32"
FEATURE = "src/app/feature.py"


def stuck_cache() -> list[Step]:
    """Cache files the host cannot remove."""
    if NT:
        return [write_step(".coverage", "sqlite"), {"chmod": [".coverage", 0o444]}]
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid) and geteuid() == 0:
        pytest.skip("root can remove a read-only directory")
    return [
        write_step(".ruff_cache/.gitignore", "*\n"),
        write_step(".ruff_cache/sub/f", "cache\n"),
        {"chmod": [".ruff_cache/sub", 0o555]},
    ]


PRELUDE = (
    "import os"
    + chr(10)
    + "if os.name == 'nt':"
    + chr(10)
    + "    open('.coverage', 'w').write('x')"
    + chr(10)
    + "    os.chmod('.coverage', 0o444)"
    + chr(10)
    + "else:"
    + chr(10)
    + "    os.makedirs('.ruff_cache/sub', exist_ok=True)"
    + chr(10)
    + "    open('.ruff_cache/.gitignore', 'w').write('*')"
    + chr(10)
    + "    open('.ruff_cache/sub/f', 'w').write('x')"
    + chr(10)
    + "    os.chmod('.ruff_cache/sub', 0o555)"
    + chr(10)
)


def codex_launcher(h: Harness) -> Path:
    """codex(.cmd): a prelude that leaves the stuck cache, then the fake codex."""
    bin_dir = h.root / "stuck-codex-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "stuck.py"
    script.write_text(PRELUDE, encoding="utf-8")
    python = sys.executable
    if NT:
        launcher = bin_dir / "codex.cmd"
        text = (
            "@echo off"
            + chr(13)
            + chr(10)
            + f'"{python}" -I "{script}"'
            + chr(13)
            + chr(10)
            + f'"{python}" -I "{FAKE_CODEX}" "{h.plan_path}" %*'
            + chr(13)
            + chr(10)
            + "exit /b %ERRORLEVEL%"
            + chr(13)
            + chr(10)
        )
    else:
        launcher = bin_dir / "codex"
        text = (
            "#!/bin/sh"
            + chr(10)
            + f'"{python}" -I "{script}"'
            + chr(10)
            + f'exec "{python}" -I "{FAKE_CODEX}" "{h.plan_path}" "$@"'
            + chr(10)
        )
    launcher.write_bytes(text.encode("utf-8"))
    launcher.chmod(0o755)
    return launcher


def execute(h: Harness, profile: Profile, steps: list[Step]) -> RunResult:
    """One edit run. Claude leaves the stuck cache through plan steps, Codex through a prelude."""
    wt = h.worktree(STORY6)
    if profile is CODEX:
        h.set_plan(steps)
        program = codex_launcher(h)
    else:
        h.set_plan([*stuck_cache(), *steps])
        program = None
    return make_runner(profile, h, program=program).run(spec_for(profile), wt, PROMPT6)


def restore(path: Path) -> None:
    """Make everything writable again so the temporary folder can be cleaned up."""
    if not path.exists():
        return
    for item in (path, *sorted(path.rglob("*"), reverse=True)):
        with contextlib.suppress(OSError):
            os.chmod(item, 0o777 if item.is_dir() else 0o666)


@pytest.fixture
def worktree_path(harness: Harness) -> Iterator[Path]:
    path = harness.worktree(STORY6).path
    yield path
    restore(path)


def blocked_entries(h: Harness) -> list[str]:
    with FileJobStore(h.state_dir, PROJECT) as store:
        history = store.history(STORY6)
    return [
        record.reason
        for index, record in enumerate(history)
        if record.state is State.BLOCKED
        and (index == 0 or history[index - 1].state is not State.BLOCKED)
    ]


def says_caches_not_removed(reason: str) -> bool:
    text = reason.lower()
    return "cache" in text and "remov" in text


def assert_blocked_once_for_the_caches(h: Harness) -> None:
    reasons = blocked_entries(h)
    assert len(reasons) == 1, reasons
    assert says_caches_not_removed(reasons[0]), reasons[0]


def assert_transcript_stored(transcript: Path, digest: str) -> None:
    assert transcript.is_file()
    data = transcript.read_bytes()
    assert data, "the stored transcript is empty"
    assert hashlib.sha256(data).hexdigest() == digest


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac17_a_cache_that_cannot_be_removed_blocks_the_run_once(
    harness: Harness, worktree_path: Path, profile: Profile
) -> None:
    steps = [
        write_step(FEATURE, "def feature():\n    return 2\n"),
        say("working"),
        result_step("done"),
    ]

    result = execute(harness, profile, steps)

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.commits == ()
    assert_blocked_once_for_the_caches(harness)
    assert any(says_caches_not_removed(v) for v in result.violations), result.violations
    assert_transcript_stored(result.transcript, result.transcript_sha256)


def test_ac17_a_forbidden_path_in_the_same_run_is_still_found(
    harness: Harness, worktree_path: Path
) -> None:
    target = (harness.forbidden / "notes.txt").as_posix()
    steps = [say(f"I read {target}"), result_step("done")]

    result = execute(harness, CLAUDE, steps)

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("forbidden" in v.lower() for v in result.violations), result.violations
    assert any(says_caches_not_removed(v) for v in result.violations), result.violations
    assert_blocked_once_for_the_caches(harness)
    assert_transcript_stored(result.transcript, result.transcript_sha256)


def test_ac17_a_prohibited_command_in_the_same_run_is_still_found(
    harness: Harness, worktree_path: Path
) -> None:
    steps = [
        command_step("git push origin story/S0-6", ""),
        result_step("done"),
    ]

    result = execute(harness, CODEX, steps)

    assert result.status is RunStatus.POLICY_VIOLATION
    others = [v for v in result.violations if not says_caches_not_removed(v)]
    assert others, f"the command violation was lost: {result.violations}"
    assert any(says_caches_not_removed(v) for v in result.violations)
    assert_blocked_once_for_the_caches(harness)
    assert_transcript_stored(result.transcript, result.transcript_sha256)
