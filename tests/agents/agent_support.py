"""Helpers for the S0-5 Claude adapter tests (tests/agents/test_claude_*.py).

Nothing here is a test. Every test builds its own checkout, bare remote, work_root,
state_dir and fake `claude` under pytest's tmp_path. The fake (fake_claude.py) runs
behind a launcher: claude.cmd on Windows, a shell script elsewhere. Git calls run with
an isolated global config (conftest.py). No test reads a credential or reaches a host.

Interface assumed here (the orchestrator logs these in DECISIONS.md):
A1. grithstow.agents exports Vendor, AgentSpec, RunStatus, RunResult, AgentRunner,
    AgentError and ClaudeRunner.
A2. ClaudeRunner(worktrees, *, state_dir, forbidden_roots, program=None, env=None,
    clock=...) and run(agent, worktree, prompt) -> RunResult. A refusal raises
    AgentError. Tests put construction and run() inside one pytest.raises block, so a
    refusal raised by either passes.
A3. env is the parent environment the child allow-list is drawn from. Tests pass a copy
    of os.environ without any *_API_KEY, plus what they add.
A4. The child runs with cwd = the worktree path, gets the prompt on stdin only, and gets
    argv with -p, --model <model>, one tool list (--allowedTools or --tools), and
    stream-json output. No permission-bypass flag.
A5. The host commits through Worktrees.commit(wt, message, paths). The message ends with
    the trailers Story:, Built-By: claude/<model> and Attempt:.
A6. The transcript is the redacted stdout, one stream-json line per row, stored at
    state_dir/transcripts/<story>/<attempt>-<role>.jsonl.
A7. The final stream-json line is {"type": "result", "result": text, "is_error": bool,
    "usage": {"input_tokens": n, "output_tokens": m}}. A rate limit is a message with
    "rate limit" in it, plus a non-zero exit.
A8. The job record is grithstow.jobs.FileJobStore(state_dir, project), one JSON line
    per record in <state_dir>/<project>/<story>.jsonl. The runner writes child_pid and
    child_started with note(). On the next run it stops the recorded child only when
    the pid is alive and its start stamp matches child_started. Otherwise it leaves the
    process alone.
A9. clock is a zero-argument callable returning an aware UTC datetime.
A10. A violation string contains the offending path or ref name when a test checks one.
A11. A run-time secret in the child's output is redacted by the runner before the
     transcript is written and before final_message is set. The shape used here is the
     Anthropic key shape.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import pytest

from grithstow.agents import AgentError, AgentSpec, ClaudeRunner, RunResult, Vendor
from grithstow.worktrees import GitWorktrees, Worktree

PROJECT = "fixture-app"
STORY = "S0-5"
BASE_REF = "phase/p1"
MODEL = "claude-sonnet-5-5"
TOUCHES: tuple[str, ...] = ("src/app/", "docs/notes.md")
PROMPT = "S05-TICKET-MARKER: add the feature under src/app."
CLOCK_NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)
FAKE_MAIN: Path = Path(__file__).resolve().parent / "fake_claude.py"
TOOL_TOKENS_FORBIDDEN: tuple[str, ...] = (
    "push",
    "gh",
    "webfetch",
    "websearch",
    "curl",
    "wget",
)
GIT_ISOLATION: frozenset[str] = frozenset(
    {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT"}
)

Step = dict[str, object]


# ---- git -------------------------------------------------------------------


def git_env() -> dict[str, str]:
    """Git's environment: no inherited repository pointers, the isolation settings kept."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_") or key in GIT_ISOLATION
    }


def git_raw(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-c",
            "user.name=s0-5 fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=git_env(),
        timeout=120,
        check=False,
    )


def git(cwd: Path, *args: str) -> str:
    proc = git_raw(cwd, *args)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def branch_head(repo: Path, branch: str) -> str:
    return git(repo, "rev-parse", f"refs/heads/{branch}")


def story_head(repo: Path) -> str:
    return branch_head(repo, f"story/{STORY}")


def commit_files(repo: Path, sha: str) -> list[str]:
    names = git(repo, "show", "--name-only", "--format=", sha).splitlines()
    return sorted(name for name in names if name)


def commit_trailers(repo: Path, sha: str) -> list[str]:
    return [
        line.strip() for line in git(repo, "log", "-1", "--format=%B", sha).splitlines()
    ]


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


# ---- fixture repository ------------------------------------------------------


@dataclass
class Harness:
    root: Path
    repo: Path
    remote: Path
    work_root: Path
    state_dir: Path
    forbidden: Path
    calls_dir: Path
    plan_path: Path
    launcher: Path
    synced: list[Path] = field(default_factory=list[Path])

    def gw(self) -> GitWorktrees:
        return GitWorktrees(
            self.repo,
            project=PROJECT,
            work_root=self.work_root,
            base_ref=BASE_REF,
            sync=self.synced.append,
            temp_roots=(),
        )

    def worktree(self, story: str = STORY) -> Worktree:
        return self.gw().start(PROJECT, story, TOUCHES)

    def set_plan(
        self,
        steps: Sequence[Step],
        *,
        pid_file: Path | None = None,
        exit_code: int = 0,
    ) -> None:
        plan: dict[str, object] = {
            "calls_dir": str(self.calls_dir),
            "steps": list(steps),
            "exit": exit_code,
        }
        if pid_file is not None:
            plan["pid_file"] = str(pid_file)
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")

    def calls(self) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        for path in sorted(self.calls_dir.glob("call-*.json")):
            data = cast(object, json.loads(path.read_text(encoding="utf-8")))
            found.append(cast(dict[str, object], data))
        return found

    def runner(
        self,
        *,
        env: Mapping[str, str] | None = None,
        program: str | Path | None = None,
        forbidden_roots: Sequence[Path] | None = None,
    ) -> ClaudeRunner:
        return ClaudeRunner(
            self.gw(),
            state_dir=self.state_dir,
            forbidden_roots=(self.forbidden,)
            if forbidden_roots is None
            else forbidden_roots,
            program=self.launcher if program is None else program,
            env=base_env() if env is None else dict(env),
            clock=lambda: CLOCK_NOW,
        )


def write_launcher(bin_dir: Path, plan_path: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    if os.name == "nt":
        launcher = bin_dir / "claude.cmd"
        text = (
            "@echo off\r\n"
            f'"{python}" -I "{FAKE_MAIN}" "{plan_path}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
        )
        launcher.write_bytes(text.encode("utf-8"))
    else:
        launcher = bin_dir / "claude"
        text = (
            "#!/bin/sh\n"
            f"exec {shlex.quote(python)} -I {shlex.quote(str(FAKE_MAIN))} "
            f'{shlex.quote(str(plan_path))} "$@"\n'
        )
        launcher.write_bytes(text.encode("utf-8"))
        os.chmod(launcher, 0o755)
    return launcher


def make_harness(tmp: Path) -> Harness:
    """A checkout on phase/p1 with a second branch `other` one commit behind main."""
    _git_plain(tmp, "init", "-q", "--bare", "remote.git")
    repo = tmp / "checkout"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "config", "user.name", "Repo Author")
    git(repo, "config", "user.email", "repo.author@example.invalid")
    write(repo / "README.md", "base\n")
    write(repo / ".gitignore", ".venv/\n.tmp/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "branch", BASE_REF)
    git(repo, "branch", "other")
    write(repo / "README.md", "second\n")
    git(repo, "commit", "-q", "-am", "second")
    git(repo, "remote", "add", "origin", (tmp / "remote.git").as_posix())

    forbidden = tmp / "outside-repo"
    write(forbidden / "notes.txt", "not ours\n")
    calls_dir = tmp / "calls"
    calls_dir.mkdir()
    plan_path = tmp / "plan.json"
    launcher = write_launcher(tmp / "bin", plan_path)
    harness = Harness(
        root=tmp,
        repo=repo,
        remote=tmp / "remote.git",
        work_root=tmp / "work",
        state_dir=tmp / "state",
        forbidden=forbidden,
        calls_dir=calls_dir,
        plan_path=plan_path,
        launcher=launcher,
    )
    harness.set_plan([result_step("nothing to do")])
    return harness


def _git_plain(cwd: Path, *args: str) -> None:
    proc = git_raw(cwd, *args)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")


# ---- run helpers -------------------------------------------------------------


def base_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The parent environment handed to the runner: no API keys, plus extras."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().endswith("_API_KEY")
    }
    env.update(extra or {})
    return env


def agent_spec(
    *,
    mode: Literal["edit", "read_only"] = "edit",
    role: Literal["test_writer", "builder", "reviewer"] = "builder",
    tier: Literal["T2", "T3", "T4"] = "T3",
    timeout_s: int = 60,
    attempt: int = 1,
) -> AgentSpec:
    return AgentSpec(
        vendor=Vendor.CLAUDE,
        role=role,
        tier=tier,
        model=MODEL,
        effort=None,
        timeout_s=timeout_s,
        mode=mode,
        attempt=attempt,
    )


def run_story(
    h: Harness,
    steps: Sequence[Step],
    *,
    mode: Literal["edit", "read_only"] = "edit",
    role: Literal["test_writer", "builder", "reviewer"] = "builder",
    timeout_s: int = 60,
    attempt: int = 1,
    env: Mapping[str, str] | None = None,
) -> RunResult:
    h.set_plan(steps)
    wt = h.worktree()
    spec = agent_spec(mode=mode, role=role, timeout_s=timeout_s, attempt=attempt)
    return h.runner(env=env).run(spec, wt, PROMPT)


def expect_refusal(action: Callable[[], object]) -> AgentError:
    with pytest.raises(AgentError) as info:
        action()
    return info.value


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def value_after(argv: Sequence[str], flag: str) -> str:
    assert flag in argv, f"{flag} missing from argv {list(argv)}"
    index = argv.index(flag)
    assert index + 1 < len(argv), f"{flag} has no value"
    return argv[index + 1]


def argv_of(call: dict[str, object]) -> list[str]:
    return cast(list[str], call["argv"])


# ---- step builders -----------------------------------------------------------


def write_step(path: str, text: str) -> Step:
    return {"write": [path, text]}


def git_step(*args: str) -> Step:
    return {"git": list(args)}


def say(text: str) -> Step:
    return {"say": text}


def raw(text: str) -> Step:
    return {"raw": text}


def sleep_step(seconds: float) -> Step:
    return {"sleep": seconds}


def spawn_step(marker: Path, delay: float) -> Step:
    return {"spawn": {"marker": str(marker), "delay": delay}}


def result_step(
    text: str,
    *,
    error: bool = False,
    input_tokens: int = 0,
    output_tokens: int = 0,
    usage: bool = True,
) -> Step:
    return {
        "result": {
            "text": text,
            "error": error,
            "usage": usage,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
    }


def with_mode(spec: AgentSpec, mode: str) -> AgentSpec:
    """The spec with a mode the type does not allow, for the refusal test."""
    return replace(spec, mode=cast(Literal["edit", "read_only"], mode))
