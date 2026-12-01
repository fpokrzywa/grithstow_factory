"""S0-5 acceptance: resume stops an orphan child, and leaves a reused pid alone.

An orphan is a claude child left behind by a run whose host died. The job record names
it with child_pid and child_started. The orphan test starts a real host process that
runs the adapter, waits until the record names the child, then kills the host. The next
run must stop the orphan before it starts.

The reused-pid test writes a record whose child_pid belongs to an unrelated process,
with a start stamp that cannot match it. That process must survive the next run.

Assumed (logged in DECISIONS.md): the runner writes child_pid and child_started with
FileJobStore.note() and matches the start stamp itself. The tests never compute a stamp.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from agent_support import (
    BASE_REF,
    MODEL,
    PROJECT,
    PROMPT,
    STORY,
    TOUCHES,
    Harness,
    agent_spec,
    base_env,
    result_step,
    say,
    sleep_step,
    write,
    write_step,
)

from grithstow.agents import RunStatus
from grithstow.jobs import FileJobStore, State

SRC: Path = Path(__file__).resolve().parents[2] / "src"
STALE_STAMP = "2001-01-01T00:00:00Z"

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


def put_job_in_build(h: Harness) -> None:
    with FileJobStore(h.state_dir, PROJECT) as store:
        store.advance(STORY, State.QUEUED, reason="test: imported")
        for state in (
            State.READY,
            State.PREPARING,
            State.WRITING_TESTS,
            State.BUILDING,
        ):
            store.advance(STORY, state, reason=f"test: {state.value}")


def last_job_record(h: Harness) -> dict[str, object] | None:
    path = h.state_dir / PROJECT / f"{STORY}.jsonl"
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
        return cast(dict[str, object], json.loads(lines[-1]))
    except (OSError, ValueError, IndexError):
        return None


def child_recorded(h: Harness) -> bool:
    record = last_job_record(h)
    return (
        record is not None
        and record.get("child_pid") is not None
        and isinstance(record.get("child_started"), str)
    )


def wait_until(condition: Callable[[], bool], seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the child to be recorded")
        time.sleep(0.2)


def start_host(h: Harness) -> subprocess.Popen[bytes]:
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


def pid_alive(pid: int) -> bool:
    if os.name != "nt":
        stat = Path(f"/proc/{pid}/stat")
        if stat.is_file():
            with suppress(OSError, IndexError):
                state = stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
                return state != "Z"
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    kernel = cast(Any, ctypes).WinDLL("kernel32", use_last_error=True)
    synchronize = 0x00100000
    handle = kernel.OpenProcess(synchronize, False, pid)
    if not handle:
        return False
    try:
        return bool(kernel.WaitForSingleObject(handle, 0) != 0)
    finally:
        kernel.CloseHandle(handle)


def kill_quietly(pid: int) -> None:
    with suppress(OSError):
        os.kill(pid, signal.SIGTERM)


def test_orphan_of_an_earlier_run_is_stopped_before_a_new_run(
    harness: Harness,
) -> None:
    orphan_pid_file = harness.root / "orphan.pid"
    harness.set_plan([say("working"), sleep_step(120)], pid_file=orphan_pid_file)
    wt = harness.worktree()
    put_job_in_build(harness)
    host = start_host(harness)
    orphan: int | None = None
    try:
        wait_until(lambda: orphan_pid_file.is_file() and child_recorded(harness), 60)
        orphan = int(orphan_pid_file.read_text(encoding="utf-8"))
        host.kill()
        host.wait(timeout=30)

        harness.set_plan(
            [write_step("src/app/feature.py", "x = 1\n"), result_step("resumed")]
        )
        result = harness.runner().run(agent_spec(), wt, PROMPT)

        assert result.status is RunStatus.OK
        assert not pid_alive(orphan), "the orphan survived the resume"
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=30)
        if orphan is not None and pid_alive(orphan):
            kill_quietly(orphan)


def test_reused_pid_with_another_start_time_is_left_alone(harness: Harness) -> None:
    wt = harness.worktree()
    put_job_in_build(harness)
    unrelated = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with FileJobStore(harness.state_dir, PROJECT) as store:
            store.note(STORY, child_pid=unrelated.pid, child_started=STALE_STAMP)

        harness.set_plan(
            [write_step("src/app/feature.py", "x = 1\n"), result_step("resumed")]
        )
        result = harness.runner().run(agent_spec(), wt, PROMPT)

        assert result.status is RunStatus.OK
        assert unrelated.poll() is None, "the run stopped a process it did not start"
    finally:
        unrelated.kill()
        unrelated.wait(timeout=30)
