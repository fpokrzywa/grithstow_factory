"""P1-fix S10-N5: `python -m grithstow` runs a scratch project on a local PR host.

The command line is run as a child process on a scratch factory root, so no real project,
GitHub repository, claude or codex is reached: gh, claude and codex on PATH are stubs that
only write their argv to a log and fail, the work root and the state dir are scratch
folders. The tests check, at the command line, that

- there is an option that uses LocalPrHost (a folder under the state dir) instead of GitHub,
  and a run with it never calls gh;
- --tickets is required: no default to the whole backlog, a refusal with a message.

Assumptions (the orchestrator logs them):
L1. The local option is the one whose name has "local" in it in `--help`. It is a flag; the
    PR folder is made under the state dir by the program.
L2. The scratch project is named grithstow_factory (the project choice and its GitHub name
    are fixed in config); only its repo path points at a scratch repository, and the
    process finds its factory root through the module's own file (the test sets it).
L3. A run of a scratch ticket with stub agents ends by itself: exit 0 or 1, never a hang.
L4. The product CI wait (a project with no CI must not wait for CI "none" forever) is not
    reachable here without a full build, gates and review: it stays for the live run.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from loop_kit import git, write_text

REPO_ROOT = Path(__file__).resolve().parents[2]
PROJECT = "grithstow_factory"
RUNNER = """\
import sys

import grithstow.__main__ as entry

entry.__file__ = sys.argv[1]
sys.argv = ["grithstow", *sys.argv[2:]]
raise SystemExit(entry.main())
"""
TICKET = """\
id: DUM-1
phase: P1
epic: Scratch
story: As a tester, I want a dummy story.
acceptance_criteria:
- Given nothing, when run, then something
size: XS
points: 1
depends_on: []
touches:
- src/dummy/
risk: null
private: false
role_hint: builder
maturity: L1
"""
FAKE_NAMES = ("gh", "claude", "codex")


class Scratch:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.factory = root / "factory"
        self.state = root / "state"
        self.work = root / "work"
        self.bin = root / "bin"
        self.log = root / "calls.log"
        self.repo = root / "scratch-repo"
        self.entry = self.factory / "src" / "grithstow" / "__main__.py"
        self.runner = root / "runner.py"
        self.tickets = self.factory / "backlog" / "tickets"
        self._build()

    def _build(self) -> None:
        shutil.copytree(REPO_ROOT / "config", self.factory / "config")
        write_text(
            self.factory / "config" / "factory.yaml",
            f"work_root: {self.work.as_posix()}\nprojects:\n  {PROJECT}:\n"
            f"    repo: {self.repo.as_posix()}\n    base_ref: phase/p1\n"
            "    github_repo: fpokrzywa/grithstow_factory\n",
        )
        write_text(self.tickets / "DUM-1.yaml", TICKET)
        (self.factory / "ledger").mkdir()
        self.work.mkdir()
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "phase/p1")
        write_text(self.repo / "README.md", "scratch\n")
        git(self.repo, "add", "-A")
        git(
            self.repo,
            "-c",
            "user.name=tester",
            "-c",
            "user.email=tester@example.invalid",
            "commit",
            "-q",
            "-m",
            "base",
        )
        write_text(self.runner, RUNNER)
        self.bin.mkdir()
        for name in FAKE_NAMES:
            self._fake(name)

    def _fake(self, name: str) -> None:
        if os.name == "nt":
            text = f'@echo off\r\necho {name} %* >> "{self.log}"\r\nexit /b 1\r\n'
            (self.bin / f"{name}.cmd").write_bytes(text.encode("utf-8"))
        else:
            text = f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\nexit 1\n'
            path = self.bin / name
            path.write_bytes(text.encode("utf-8"))
            os.chmod(path, 0o755)

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().endswith(("_API_KEY", "_TOKEN"))
            and not key.startswith(("GIT_", "GRITHSTOW_"))
        }
        path_key = next((key for key in env if key.upper() == "PATH"), "PATH")
        env[path_key] = f"{self.bin}{os.pathsep}{env.get(path_key, '')}"
        env["GRITHSTOW_WORK"] = str(self.work)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        env["HOME"] = env["USERPROFILE"] = str(self.root)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_TERMINAL_PROMPT"] = "0"
        return subprocess.run(
            [sys.executable, str(self.runner), str(self.entry), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=self.root,
            timeout=180,
            check=False,
        )


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


def local_option(scratch: Scratch) -> str:
    done = scratch.run("--help")
    found = re.findall(r"--[a-z][a-z-]*local[a-z-]*", done.stdout + done.stderr)
    assert found, "no option with 'local' in its name in --help"
    return found[0]


# ---- the local PR host option -------------------------------------------------------------


def test_help_lists_an_option_for_the_local_pr_host(scratch: Scratch) -> None:
    assert local_option(scratch)


def test_a_local_run_is_accepted_and_ends_by_itself(scratch: Scratch) -> None:
    option = local_option(scratch)

    done = scratch.run(
        "--state-dir",
        str(scratch.state),
        "--tickets",
        str(scratch.tickets),
        option,
    )

    assert done.returncode in (0, 1), done.stderr
    assert "unrecognized" not in done.stderr


def test_a_local_run_never_calls_gh(scratch: Scratch) -> None:
    option = local_option(scratch)

    scratch.run(
        "--state-dir",
        str(scratch.state),
        "--tickets",
        str(scratch.tickets),
        option,
    )

    assert [line for line in scratch.calls() if line.startswith("gh")] == []


def test_a_local_run_keeps_its_files_under_the_state_dir(scratch: Scratch) -> None:
    option = local_option(scratch)

    scratch.run(
        "--state-dir",
        str(scratch.state),
        "--tickets",
        str(scratch.tickets),
        option,
    )

    assert scratch.state.is_dir()
    assert not (scratch.factory / "state").exists()
    assert not list(scratch.repo.glob("*.json"))


# ---- --tickets is required --------------------------------------------------------------


def test_a_run_without_tickets_is_refused_with_a_message(scratch: Scratch) -> None:
    done = scratch.run("--state-dir", str(scratch.state))

    assert done.returncode != 0
    assert "--tickets" in done.stderr


def test_a_refused_run_starts_nothing(scratch: Scratch) -> None:
    scratch.run("--state-dir", str(scratch.state))

    assert scratch.calls() == []
    assert not (scratch.state / PROJECT).exists()


def test_a_local_run_without_tickets_is_refused_too(scratch: Scratch) -> None:
    option = local_option(scratch)

    done = scratch.run("--state-dir", str(scratch.state), option)

    assert done.returncode != 0
    assert "--tickets" in done.stderr
    assert scratch.calls() == []


# ---- controls ---------------------------------------------------------------------------


def test_a_run_without_a_state_dir_is_still_refused(scratch: Scratch) -> None:
    done = scratch.run("--tickets", str(scratch.tickets))

    assert done.returncode != 0
    assert "--state-dir" in done.stderr
    assert scratch.calls() == []
