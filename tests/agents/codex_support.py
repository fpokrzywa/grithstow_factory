"""Helpers for the S0-6 Codex adapter tests and the cross-vendor conformance suite.

Nothing here is a test. Every test builds its own checkout, bare remote, work_root,
state_dir and fake launchers under pytest's tmp_path (agent_support.make_harness). The
Claude fake (fake_claude.py) and the Codex fake (fake_codex.py) take the same plan, so one
set of steps gives each vendor its own event stream. No test reads a credential or
reaches a host, and the real `codex` and `claude` are never started.

Interface assumed here (the orchestrator logs these in DECISIONS.md):
C1. grithstow.agents exports CodexRunner, with the same constructor and run() as
    ClaudeRunner: CodexRunner(worktrees, *, state_dir, forbidden_roots, program=None,
    env=None, clock=...). The tests look it up by name when they run, so collection never
    fails before the build; a missing class fails each Codex test.
C2. Codex's argv is exactly, in this order:
    exec --ignore-user-config --ignore-rules --ephemeral --json --sandbox <workspace-write|read-only>
    -C <worktree> -m <model> [-c model_reasoning_effort=<effort>]
    [-c windows.sandbox="elevated" on Windows] -
    The sandbox is workspace-write for edit and read-only for read_only. <effort> is
    AgentSpec.effort when it is set, else "high" at T4 (config/routing.yaml,
    codex_reasoning), else the flag is absent.
C3. The model is always passed with -m, from the spec, never from Codex's own config.
C4. The prompt goes on stdin, after the factory rules; the argv ends with "-".
C5. Codex's usage-limit message is "You've hit your usage limit" in a turn.failed
    error with a non-zero exit. This text is the fake's; the real wording may differ.
C6. A turn.completed event is the end of a successful run. Its usage gives the tokens.
C7. A rate limit in Claude is detected by the existing text rule (S0-5).
"""

from __future__ import annotations

import importlib
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from agent_support import (
    BASE_REF,
    CLOCK_NOW,
    MODEL,
    PROJECT,
    TOUCHES,
    Harness,
    Step,
    argv_of,
    base_env,
    branch_head,
    say,
    value_after,
    write,
)

from grithstow.agents import AgentRunner, AgentSpec, RunResult, Vendor
from grithstow.jobs import FileJobStore, State

STORY6 = "S0-6"
PROMPT6 = "S06-TICKET-MARKER: add the feature under src/app."
FAKE_CODEX: Path = Path(__file__).resolve().parent / "fake_codex.py"
RULE_LINE = "Never import, copy, port, or derive code"
CODEX_MODEL = "gpt-6.2-sol"
TIER_MODELS: dict[str, str] = {
    "T2": "gpt-6-luna",
    "T3": "gpt-6.2-sol",
    "T4": "gpt-6.2-astra",
}
CODEX_RATE_LIMIT = "You've hit your usage limit. Try again later."
CLAUDE_RATE_LIMIT = "rate limit reached, try again later"

Role = Literal["test_writer", "builder", "reviewer"]
Tier = Literal["T2", "T3", "T4"]
Mode = Literal["edit", "read_only"]


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    vendor: Vendor
    runner: str
    model: str
    rate_limit: str

    @property
    def built_by(self) -> str:
        return f"{self.name}/{self.model}"


CLAUDE = Profile(
    name="claude",
    vendor=Vendor.CLAUDE,
    runner="ClaudeRunner",
    model=MODEL,
    rate_limit=CLAUDE_RATE_LIMIT,
)
CODEX = Profile(
    name="codex",
    vendor=Vendor.CODEX,
    runner="CodexRunner",
    model=CODEX_MODEL,
    rate_limit=CODEX_RATE_LIMIT,
)
PROFILES: tuple[Profile, Profile] = (CLAUDE, CODEX)
PROFILE_IDS: tuple[str, str] = ("claude", "codex")


# ---- runners and launchers ---------------------------------------------------


def runner_class(profile: Profile) -> Callable[..., AgentRunner]:
    module = importlib.import_module("grithstow.agents")
    return cast(Callable[..., AgentRunner], getattr(module, profile.runner))


def codex_launcher(h: Harness) -> Path:
    """codex.cmd on Windows, a shell script elsewhere, running fake_codex.py."""
    bin_dir = h.root / "codex-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    if os.name == "nt":
        launcher = bin_dir / "codex.cmd"
        text = (
            "@echo off\r\n"
            f'"{python}" -I "{FAKE_CODEX}" "{h.plan_path}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
        )
        launcher.write_bytes(text.encode("utf-8"))
    else:
        launcher = bin_dir / "codex"
        text = (
            "#!/bin/sh\n"
            f"exec {shlex.quote(python)} -I {shlex.quote(str(FAKE_CODEX))} "
            f'{shlex.quote(str(h.plan_path))} "$@"\n'
        )
        launcher.write_bytes(text.encode("utf-8"))
        os.chmod(launcher, 0o755)
    return launcher


def program_for(profile: Profile, h: Harness) -> Path:
    return h.launcher if profile.vendor is Vendor.CLAUDE else codex_launcher(h)


def make_runner(
    profile: Profile,
    h: Harness,
    *,
    env: Mapping[str, str] | None = None,
    program: str | Path | None = None,
    forbidden_roots: Sequence[Path] | None = None,
) -> AgentRunner:
    build = runner_class(profile)
    return build(
        h.gw(),
        state_dir=h.state_dir,
        forbidden_roots=(h.forbidden,)
        if forbidden_roots is None
        else tuple(forbidden_roots),
        program=program_for(profile, h) if program is None else program,
        env=base_env() if env is None else dict(env),
        clock=lambda: CLOCK_NOW,
    )


def spec_for(
    profile: Profile,
    *,
    role: Role = "builder",
    tier: Tier = "T3",
    mode: Mode = "edit",
    timeout_s: int = 60,
    attempt: int = 1,
    effort: str | None = None,
    model: str | None = None,
) -> AgentSpec:
    return AgentSpec(
        vendor=profile.vendor,
        role=role,
        tier=tier,
        model=profile.model if model is None else model,
        effort=effort,
        timeout_s=timeout_s,
        mode=mode,
        attempt=attempt,
    )


def execute(
    h: Harness,
    profile: Profile,
    steps: Sequence[Step],
    *,
    exit_code: int = 0,
    env: Mapping[str, str] | None = None,
    role: Role = "builder",
    mode: Mode = "edit",
    tier: Tier = "T3",
    timeout_s: int = 60,
    attempt: int = 1,
    effort: str | None = None,
    model: str | None = None,
) -> RunResult:
    h.set_plan(steps, exit_code=exit_code)
    wt = h.worktree(STORY6)
    spec = spec_for(
        profile,
        role=role,
        tier=tier,
        mode=mode,
        timeout_s=timeout_s,
        attempt=attempt,
        effort=effort,
        model=model,
    )
    return make_runner(profile, h, env=env).run(spec, wt, PROMPT6)


def assert_nothing_ran(h: Harness, base_sha: str) -> None:
    assert h.calls() == []
    assert not (h.state_dir / "transcripts").exists()
    assert branch_head(h.repo, f"story/{STORY6}") == base_sha


def codex_argv(
    h: Harness,
    *,
    tier: Tier = "T3",
    mode: Mode = "edit",
    role: Role = "builder",
    effort: str | None = None,
) -> tuple[list[str], Path]:
    """The argv of one Codex run, and the worktree path it was given."""
    wt = h.worktree(STORY6)
    h.set_plan([say("looked around")])
    make_runner(CODEX, h).run(
        spec_for(
            CODEX,
            role=role,
            tier=tier,
            mode=mode,
            effort=effort,
            model=TIER_MODELS[tier],
        ),
        wt,
        PROMPT6,
    )
    calls = h.calls()
    assert len(calls) == 1, f"expected one child call, saw {len(calls)}"
    return argv_of(calls[0]), wt.path


def with_worktree_placeholder(argv: Sequence[str], worktree: Path) -> list[str]:
    """argv with the -C value checked against the worktree, then replaced by a token."""
    value = value_after(argv, "-C")
    assert Path(value).resolve() == worktree.resolve(), f"-C points at {value}"
    replaced = list(argv)
    replaced[replaced.index("-C") + 1] = "<worktree>"
    return replaced


# ---- step builders ----------------------------------------------------------


def finish_step(
    *, input_tokens: int = 0, output_tokens: int = 0, usage: bool = True
) -> Step:
    return {
        "finish": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "usage": usage,
        }
    }


def command_step(text: str, output: str = "") -> Step:
    return {"command": {"text": text, "output": output}}


def change_step(*paths: str) -> Step:
    return {"change": list(paths)}


def event_step(event: dict[str, object]) -> Step:
    return {"event": event}


# ---- orphan recovery --------------------------------------------------------

HOST_SCRIPT = """\
import importlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, cfg["src"])

from grithstow.agents import AgentSpec, Vendor
from grithstow.worktrees import GitWorktrees

gw = GitWorktrees(
    Path(cfg["repo"]),
    project=cfg["project"],
    work_root=Path(cfg["work_root"]),
    base_ref=cfg["base_ref"],
    sync=lambda path: None,
    temp_roots=(),
)
wt = gw.start(cfg["project"], cfg["story"], tuple(cfg["touches"]))
spec = AgentSpec(
    vendor=Vendor(cfg["vendor"]),
    role="builder",
    tier="T3",
    model=cfg["model"],
    effort=None,
    timeout_s=3600,
    mode="edit",
    attempt=1,
)
build = getattr(importlib.import_module("grithstow.agents"), cfg["runner"])
runner = build(
    gw,
    state_dir=Path(cfg["state_dir"]),
    forbidden_roots=(Path(cfg["forbidden"]),),
    program=cfg["program"],
    env=cfg["env"],
    clock=lambda: datetime(2026, 11, 25, 9, 0, tzinfo=UTC),
)
runner.run(spec, wt, cfg["prompt"])
"""


def put_job_in_build(h: Harness, story: str = STORY6) -> None:
    with FileJobStore(h.state_dir, PROJECT) as store:
        store.advance(story, State.QUEUED, reason="test: imported")
        for state in (
            State.READY,
            State.PREPARING,
            State.WRITING_TESTS,
            State.BUILDING,
        ):
            store.advance(story, state, reason=f"test: {state.value}")


def last_job_record(h: Harness, story: str = STORY6) -> dict[str, object] | None:
    path = h.state_dir / PROJECT / f"{story}.jsonl"
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
        return cast(dict[str, object], json.loads(lines[-1]))
    except (OSError, ValueError, IndexError):
        return None


def child_recorded(h: Harness, story: str = STORY6) -> bool:
    record = last_job_record(h, story)
    return (
        record is not None
        and record.get("child_pid") is not None
        and isinstance(record.get("child_started"), str)
    )


def start_host(
    h: Harness, profile: Profile, story: str = STORY6
) -> subprocess.Popen[bytes]:
    """A real host process that runs the adapter, so the test can kill it mid-run."""
    host_dir = h.root / "host"
    script = write(host_dir / "host.py", HOST_SCRIPT)
    config = {
        "src": str(Path(__file__).resolve().parents[2] / "src"),
        "repo": str(h.repo),
        "work_root": str(h.work_root),
        "state_dir": str(h.state_dir),
        "program": str(program_for(profile, h)),
        "forbidden": str(h.forbidden),
        "project": PROJECT,
        "story": story,
        "touches": list(TOUCHES),
        "base_ref": BASE_REF,
        "vendor": profile.vendor.value,
        "runner": profile.runner,
        "model": profile.model,
        "prompt": PROMPT6,
        "env": base_env(),
    }
    config_path = write(host_dir / "config.json", json.dumps(config))
    return subprocess.Popen(
        [sys.executable, "-I", str(script), str(config_path)],
        env=base_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
