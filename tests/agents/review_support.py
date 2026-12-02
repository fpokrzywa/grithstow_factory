"""Helpers for the review-finding tests of S0-5 (test_claude_review_*.py).

Nothing here is a test. It builds on agent_support.py (harness, fake, step builders).

Decisions the orchestrator logs in DECISIONS.md (the tests rely on them):
R1. ClaudeRunner takes an optional keyword `allowed_roots: Sequence[Path]`. The
    repository (GitWorktrees.repo), GitWorktrees.work_root and the worktree itself are
    ALWAYS allowed, without being listed. A path inside a forbidden root is a violation
    unless it is inside an allowed root. Paths are compared as paths (a sibling folder
    that shares a name prefix, like checkout-evil, is not inside checkout).
R2. Any policy violation, and any forbidden root in the transcript, moves the job to
    BLOCKED. A BLOCKED job refuses the next run with AgentError until a human moves it
    BLOCKED -> READY (FileJobStore.advance with a reason). The tests clear it that way.
R3. The before-state (hooks, refs, config, index, gitdir/commondir, story ref) is kept
    on disk until the run ends cleanly, so a run that never finished (host killed, or an
    exception after the child ended) is compared against it by the next run, which
    reports POLICY_VIOLATION without running a hook or committing. After a clean run
    nothing is left in state_dir beyond the lock, the job record and the transcript.
R4. Secrets are redacted by shape. The shapes covered are listed in
    test_claude_review_redaction.py. Ordinary code and prose that only contain the words
    token/password/secret stay readable; the set of controls is in the same file.
R5. A file the run added, changed or deleted outside touches is a violation unless it
    is protected droppings (.venv, .tmp ...). Ignored or untracked files that existed
    before the run and were not touched by it are not changes.
"""

from __future__ import annotations

import json
import secrets
import string
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Literal, cast

import pytest
from agent_support import (
    BASE_REF,
    MODEL,
    PROJECT,
    PROMPT,
    STORY,
    TOUCHES,
    Harness,
    Step,
    agent_spec,
    base_env,
    git,
    make_harness,
    write,
)

from grithstow.agents import ClaudeRunner, RunResult
from grithstow.jobs import FileJobStore, JobRecord, State
from grithstow.worktrees import Worktree

SRC: Path = Path(__file__).resolve().parents[2] / "src"
ALNUM = string.ascii_letters + string.digits
Mode = Literal["edit", "read_only"]


# ---- randomness: every secret-like value is made at run time ------------------


def rnd(length: int, alphabet: str = ALNUM) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


def valid_edit() -> Step:
    return {"write": ["src/app/feature.py", "def feature():\n    return 2\n"]}


# ---- runner construction ------------------------------------------------------


def make_runner(
    h: Harness,
    *,
    forbidden_roots: Sequence[Path] | None = None,
    allowed_roots: Sequence[Path] | None = None,
) -> ClaudeRunner:
    """The runner. allowed_roots is passed only when the test names it (R1)."""
    from datetime import UTC, datetime

    factory = cast("Callable[..., ClaudeRunner]", ClaudeRunner)
    extra: dict[str, object] = {}
    if allowed_roots is not None:
        extra["allowed_roots"] = tuple(allowed_roots)
    return factory(
        h.gw(),
        state_dir=h.state_dir,
        forbidden_roots=(h.forbidden,)
        if forbidden_roots is None
        else tuple(forbidden_roots),
        program=h.launcher,
        env=base_env(),
        clock=lambda: datetime(2026, 11, 25, 9, 0, tzinfo=UTC),
        **extra,
    )


def run_with(
    h: Harness,
    steps: Sequence[Step],
    *,
    mode: Mode = "edit",
    role: Literal["test_writer", "builder", "reviewer"] = "builder",
    attempt: int = 1,
    timeout_s: int = 60,
    wt: Worktree | None = None,
    forbidden_roots: Sequence[Path] | None = None,
    allowed_roots: Sequence[Path] | None = None,
) -> RunResult:
    h.set_plan(steps)
    tree = h.worktree() if wt is None else wt
    runner = make_runner(
        h, forbidden_roots=forbidden_roots, allowed_roots=allowed_roots
    )
    spec = agent_spec(mode=mode, role=role, attempt=attempt, timeout_s=timeout_s)
    return runner.run(spec, tree, PROMPT)


# ---- job state ----------------------------------------------------------------


def job_record(h: Harness) -> JobRecord | None:
    with FileJobStore(h.state_dir, PROJECT) as store:
        return store.current(STORY)


def job_state(h: Harness) -> State | None:
    record = job_record(h)
    return None if record is None else record.state


def human_clears(h: Harness) -> None:
    """How a human clears a BLOCKED job: BLOCKED -> READY with a reason (job-state.md)."""
    with FileJobStore(h.state_dir, PROJECT) as store:
        store.advance(STORY, State.READY, reason="test: a human checked and cleared it")


# ---- worktree and repository setup -------------------------------------------


def add_exclude(h: Harness, *lines: str) -> None:
    """Ignore more paths for every worktree of the fixture repository (info/exclude)."""
    exclude = h.repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    write(exclude, existing + "\n".join(lines) + "\n")


def commit_tracked(wt: Worktree, relative: str, text: str) -> None:
    """Make `relative` a tracked file on the story branch (forced past the excludes)."""
    write(wt.path / relative, text)
    git(wt.path, "add", "-f", "--", relative)
    git(wt.path, "commit", "-q", "-m", f"fixture: track {relative}")


def story_commit_count(h: Harness, wt: Worktree) -> int:
    return int(git(h.repo, "rev-list", "--count", f"{wt.base_sha}..story/{STORY}"))


def state_files(h: Harness) -> set[str]:
    if not h.state_dir.exists():
        return set()
    return {
        path.relative_to(h.state_dir).as_posix()
        for path in h.state_dir.rglob("*")
        if path.is_file()
    }


def transcript_text(path: Path) -> str:
    """Every string of the stored transcript, decoded, one per line."""
    found: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            for key, item in cast("dict[str, object]", value).items():
                found.append(key)
                walk(item)
        elif isinstance(value, list):
            for item in cast("list[object]", value):
                walk(item)

    for line in path.read_bytes().decode("utf-8").splitlines():
        walk(cast(object, json.loads(line)))
    return "\n".join(found)


def result_text(result: RunResult) -> str:
    """Every field of the result as text, for 'no secret anywhere' checks."""
    return repr(result)


# ---- a shared harness for module-scoped fixtures ------------------------------


def shared_harness(
    tmp_path_factory: pytest.TempPathFactory, name: str
) -> Iterator[Harness]:
    """One harness for a whole module, with the same isolation as conftest.py."""
    tmp = tmp_path_factory.mktemp(name)
    for folder in (tmp, *tmp.parents):
        if (folder / ".git").exists():
            pytest.fail(
                f"tmp path {tmp} is inside the git checkout {folder}", pytrace=False
            )
    global_config = write(tmp / "gitconfig-global", "")
    home = tmp / "home"
    home.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("GRITHSTOW_WORK", raising=False)
        patch.setenv("HOME", home.as_posix())
        patch.setenv("USERPROFILE", home.as_posix())
        patch.setenv("GIT_CONFIG_GLOBAL", global_config.as_posix())
        patch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        patch.setenv("GIT_TERMINAL_PROMPT", "0")
        yield make_harness(tmp)


# ---- a host process that can be killed mid-run -------------------------------

HOST_SCRIPT = """\
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, cfg["src"])

from grithstow.agents import AgentSpec, ClaudeRunner, Vendor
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
    vendor=Vendor.CLAUDE,
    role="builder",
    tier="T3",
    model=cfg["model"],
    effort=None,
    timeout_s=3600,
    mode="edit",
    attempt=1,
)
runner = ClaudeRunner(
    gw,
    state_dir=Path(cfg["state_dir"]),
    forbidden_roots=(Path(cfg["forbidden"]),),
    program=cfg["launcher"],
    env=dict(os.environ),
    clock=lambda: datetime(2026, 11, 25, 9, 0, tzinfo=UTC),
)
runner.run(spec, wt, cfg["prompt"])
"""


def start_host(h: Harness) -> subprocess.Popen[bytes]:
    """A separate process that runs the adapter against the harness (killable)."""
    host_dir = h.root / "host"
    script = write(host_dir / "host.py", HOST_SCRIPT)
    config = {
        "src": str(SRC),
        "repo": str(h.repo),
        "work_root": str(h.work_root),
        "state_dir": str(h.state_dir),
        "launcher": str(h.launcher),
        "forbidden": str(h.forbidden),
        "project": PROJECT,
        "story": STORY,
        "touches": list(TOUCHES),
        "base_ref": BASE_REF,
        "model": MODEL,
        "prompt": PROMPT,
    }
    config_path = write(host_dir / "config.json", json.dumps(config))
    return subprocess.Popen(
        [sys.executable, "-I", str(script), str(config_path)],
        env=base_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def wait_until(condition: Callable[[], bool], seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.2)


def kill_host_midrun(h: Harness, steps: Sequence[Step]) -> None:
    """Run the fake in a host process, wait until its steps are done, kill the host.

    The fake's steps end with a flag file, then it sleeps; the host is killed while the
    child is still running, as in a crash of the machine's runner.
    """
    flag = h.root / "steps-done.flag"
    flag.unlink(missing_ok=True)
    h.set_plan(
        [
            *steps,
            {"write": [str(flag), "done"]},
            {"sleep": 120},
        ]
    )
    h.worktree()
    host = start_host(h)
    try:
        wait_until(flag.is_file, 90, "the fake to finish its steps")
        host.kill()
        host.wait(timeout=30)
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=30)


def hook_step(h: Harness, marker: Path) -> list[Step]:
    """Steps that plant a pre-commit hook which writes `marker` when git runs it."""
    hook = h.repo / ".git" / "hooks" / "pre-commit"
    script = f'#!/bin/sh\necho ran > "{marker.as_posix()}"\n'
    return [
        {"write": [str(hook), script]},
        {"chmod": [str(hook), 0o755]},
    ]


def commit_step() -> Step:
    """The agent commits on the story branch itself (an empty commit)."""
    return {
        "git": [
            "-c",
            "user.name=agent",
            "-c",
            "user.email=agent@example.invalid",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "agent made this commit",
        ]
    }


def put_job_in_build(h: Harness) -> None:
    """Walk the job to BUILDING, as the orchestrator would before a build run."""
    with FileJobStore(h.state_dir, PROJECT) as store:
        store.advance(STORY, State.QUEUED, reason="test: imported")
        for state in (
            State.READY,
            State.PREPARING,
            State.WRITING_TESTS,
            State.BUILDING,
        ):
            store.advance(STORY, state, reason=f"test: {state.value}")


def host_seconds(h: Harness, steps: Sequence[Step], *, limit: float) -> float:
    """Wall time of a whole run in a host process; fails if it takes longer than limit.

    A process is used so that a scan that never ends can be killed: the test then fails
    in bounded time instead of hanging.
    """
    h.set_plan(steps)
    h.worktree()
    started = time.monotonic()
    host = start_host(h)
    try:
        host.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        host.kill()
        host.wait(timeout=30)
        pytest.fail(f"the run took longer than {limit:.0f}s (killed)", pytrace=False)
    assert host.returncode == 0, "the run raised"
    return time.monotonic() - started


def stored_transcript(h: Harness) -> str:
    path = h.state_dir / "transcripts" / STORY / "1-builder.jsonl"
    return path.read_bytes().decode("utf-8")
