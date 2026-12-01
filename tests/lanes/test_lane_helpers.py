"""S0-1 R5: the lane scripts run no helper from the worktree, before or after cleaning PATH.

codex.sh and spark.sh used to resolve `dirname`, `sed`, `head`, `uname`, `env`, `curl`
and friends through the caller's PATH before lane_environment cleaned it. When that PATH
holds the worktree (an absolute entry, `bin`, `.` or an empty entry), a program the
checkout provides ran with the host's credentials. The planted helpers below record that
they ran (a line in a log outside the worktree) and then hand over to the real program,
so a lane that still uses them still works; the lanes must not run any of them.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from repo_support import (
    CODEX_LANE,
    SPARK_LANE,
    FakeCodex,
    Repo,
    git_bash,
    lane_env,
)
from s01_support import bash_program, spark_models_server

HELPERS = (
    "dirname",
    "basename",
    "cat",
    "sed",
    "head",
    "tr",
    "grep",
    "uname",
    "env",
    "cut",
    "awk",
    "sort",
    "curl",
    "mktemp",
    "readlink",
)
PLANTED_CREDENTIALS = {
    "GH_TOKEN": "harmless-r5-value",
    "SSH_AUTH_SOCK": "harmless-r5-value",
}


def lane_bash() -> str:
    """The bash that keeps the caller's PATH order.

    Git for Windows' bin/bash.exe puts its own system folders in front of PATH, which
    hides a planted helper; usr/bin/bash.exe leaves PATH alone, as bash does elsewhere.
    """
    bash = git_bash()
    if sys.platform == "win32":
        direct = Path(bash).resolve().parents[1] / "usr" / "bin" / "bash.exe"
        if direct.is_file():
            return str(direct)
    return bash


def helper_script(name: str, real: str, log: Path) -> str:
    return (
        "#!/bin/sh\n"
        f'printf "ran {name}\\n" >> "{log.as_posix()}"\n'
        f'[ -z "${{GH_TOKEN+set}}" ] || printf "leak {name}\\n" >> "{log.as_posix()}"\n'
        f'exec "{real}" "$@"\n'
    )


def plant_helpers(worktree: Path, log: Path) -> list[str]:
    """Wrap every helper that Git Bash has, in worktree/bin and in the worktree root."""
    planted: list[str] = []
    for name in HELPERS:
        real = bash_program(name)
        if real is None:
            continue
        for folder in (worktree / "bin", worktree):
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(helper_script(name, real, log).encode("utf-8"))
            os.chmod(target, 0o755)
        planted.append(name)
    return planted


def with_path_in_front(env: dict[str, str], entry: str) -> dict[str, str]:
    key = next((name for name in env if name.upper() == "PATH"), "PATH")
    env[key] = f"{entry}{os.pathsep}{env.get(key, '')}"
    return env


def written(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []


FORMS = ("absolute", "relative", "dot", "empty")


def front_entry(form: str, worktree: Path) -> str:
    return {
        "absolute": str(worktree / "bin"),
        "relative": "bin",
        "dot": ".",
        "empty": "",
    }[form]


def cwd_for(form: str, worktree: Path, tmp_path: Path) -> Path:
    return tmp_path if form == "absolute" else worktree


def run_lane(
    lane: str,
    fake: FakeCodex,
    worktree: Path,
    ticket: Path,
    entry: str,
    cwd: Path,
    spark_url: str,
) -> CompletedProcess[str]:
    extra = dict(PLANTED_CREDENTIALS)
    script = CODEX_LANE
    if lane == "spark":
        extra["GRITHSTOW_SPARK_URL"] = spark_url
        script = SPARK_LANE
    else:
        extra["GRITHSTOW_TIER"] = "T3"
    env = with_path_in_front(lane_env(fake, extra), entry)
    return subprocess.run(
        [lane_bash(), str(script), str(worktree), str(ticket)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=cwd,
        timeout=300,
        check=False,
    )


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("lane", ["codex", "spark"])
def test_no_helper_from_the_worktree_runs(
    lane: str,
    form: str,
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    tmp_path: Path,
) -> None:
    worktree = new_repo(f"lane-{lane}-{form}").path
    log = tmp_path / "helpers.log"
    planted = plant_helpers(worktree, log)
    assert {"dirname", "sed", "env"} <= set(planted), planted
    ticket = tmp_path / "ticket.md"
    ticket.write_text("# Ticket S0-1\n\nprompt\n", encoding="utf-8")

    with spark_models_server() as url:
        proc = run_lane(
            lane,
            fake_codex,
            worktree,
            ticket,
            front_entry(form, worktree),
            cwd_for(form, worktree, tmp_path),
            url,
        )

    ran = written(log)
    assert ran == [], f"the {lane} lane ran helpers from the worktree: {ran}"
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(fake_codex.calls()) == 1, "the lane must still start the CLI once"


@pytest.mark.parametrize("lane", ["codex", "spark"])
def test_a_lane_without_planted_helpers_still_runs(
    lane: str,
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    tmp_path: Path,
) -> None:
    # Control: the same setup with nothing planted in front of PATH.
    worktree = new_repo(f"lane-{lane}-plain").path
    ticket = tmp_path / "ticket.md"
    ticket.write_text("# Ticket S0-1\n\nprompt\n", encoding="utf-8")

    with spark_models_server() as url:
        proc = run_lane(
            lane, fake_codex, worktree, ticket, str(tmp_path), tmp_path, url
        )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(fake_codex.calls()) == 1
