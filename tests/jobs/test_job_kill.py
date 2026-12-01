"""S0-3 criterion 6: killed runs resume from the last record; one runner per state folder.

Assumptions (to log in DECISIONS.md):
- Child processes run as the test's base interpreter with PYTHONPATH=src, and each prints a line to
  stdout after every durable step. The parent waits for that line (never a sleep) and then calls
  proc.kill(). The kill is the test's way of killing a process; the child never exits on its own.
- A resume is a new process that opens the store, reads current() and prints resume_step(record).
  resume_step returns the state whose step must be redone, which is the state of the last record.
- The state-folder lock is held by an open FileJobStore and dies with its process. A second
  FileJobStore on the same folder raises RunnerBusyError, in this process or another. A different folder is
  not affected.
- Waits use a timeout of WAIT_SECONDS; a child that never prints its line fails the test.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO

import pytest
from job_support import (
    PROJECT,
    REASON,
    SRC,
    STORY,
    UNFINISHED,
    job_file,
    parse_lines,
    path_to,
)

from grithstow.jobs import FileJobStore, RunnerBusyError, State

WAIT_SECONDS = 20.0

ADVANCE_CHILD = """
import sys
from pathlib import Path
from grithstow.jobs import FileJobStore, State
state_dir, project, story_id = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
with FileJobStore(state_dir, project) as store:
    for value in sys.argv[4:]:
        record = store.advance(story_id, State(value), reason="child step")
        print(f"AT {record.state.value} {record.seq}", flush=True)
    sys.stdin.read()
"""

NOTE_LOOP_CHILD = """
import sys
from pathlib import Path
from grithstow.jobs import FileJobStore, State
state_dir, project, story_id = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
with FileJobStore(state_dir, project) as store:
    for value in sys.argv[4:]:
        store.advance(story_id, State(value), reason="child step")
    count = 0
    while True:
        count += 1
        store.note(story_id, child_pid=count)
        if count % 10 == 0:
            print(f"LOOP {count}", flush=True)
"""

RESUME_CHILD = """
import json
import sys
from pathlib import Path
from grithstow.jobs import FileJobStore, resume_step
state_dir, project, story_id = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
with FileJobStore(state_dir, project) as store:
    record = store.current(story_id)
    assert record is not None
    resumed = resume_step(record)
    print(json.dumps({"state": record.state.value, "seq": record.seq,
                      "resume": resumed.value}), flush=True)
"""

LOCK_HOLDER_CHILD = """
import sys
from pathlib import Path
from grithstow.jobs import FileJobStore
with FileJobStore(Path(sys.argv[1]), sys.argv[2]):
    print("HELD", flush=True)
    sys.stdin.read()
"""

SECOND_RUNNER_CHILD = """
import sys
from pathlib import Path
from grithstow.jobs import FileJobStore, RunnerBusyError
try:
    with FileJobStore(Path(sys.argv[1]), sys.argv[2]):
        print("GOT", flush=True)
except RunnerBusyError:
    print("BUSY", flush=True)
"""


# A venv's python.exe on Windows is a launcher that starts the real interpreter: killing it would
# leave that one running for a moment. The base interpreter is the process itself.
PYTHON = str(getattr(sys, "_base_executable", "") or sys.executable)


def child_env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1"}


class Child:
    """A child interpreter whose stdout lines arrive on a queue, read on a thread."""

    def __init__(self, code: str, args: Sequence[str], stderr_path: Path) -> None:
        self._stderr_path = stderr_path
        self._stderr_file: BinaryIO = stderr_path.open("wb")
        self.proc: subprocess.Popen[str] = subprocess.Popen(
            [PYTHON, "-u", "-c", code, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr_file,
            env=child_env(),
            text=True,
            encoding="utf-8",
        )
        self._lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        stdout = self.proc.stdout
        assert stdout is not None
        for line in stdout:
            self._lines.put(line.rstrip("\n"))
        self._lines.put(None)

    def stderr(self) -> str:
        self._stderr_file.flush()
        return self._stderr_path.read_text(encoding="utf-8", errors="replace")

    def expect(self, prefix: str) -> str:
        """Wait for a stdout line that starts with prefix. No sleeps."""
        while True:
            try:
                line = self._lines.get(timeout=WAIT_SECONDS)
            except queue.Empty:
                raise AssertionError(
                    f"timed out waiting for {prefix!r}; stderr: {self.stderr()}"
                ) from None
            if line is None:
                raise AssertionError(
                    f"child exited before {prefix!r}; stderr: {self.stderr()}"
                )
            if line.startswith(prefix):
                return line

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=WAIT_SECONDS)
        self._stderr_file.close()


def run_to_end(code: str, args: Sequence[str]) -> str:
    result = subprocess.run(
        [PYTHON, "-u", "-c", code, *args],
        env=child_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=WAIT_SECONDS,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def step_values(target: State) -> list[str]:
    return [state.value for state in path_to(target)]


# Criterion 6a: killed in each unfinished state, a new process resumes from the last record.


@pytest.mark.parametrize("target", list(UNFINISHED), ids=[s.value for s in UNFINISHED])
def test_killed_run_resumes_from_its_last_record_in_each_unfinished_state(
    tmp_path: Path, target: State
) -> None:
    state_dir = tmp_path / "state"
    steps = path_to(target)
    child = Child(
        ADVANCE_CHILD,
        [str(state_dir), PROJECT, STORY, *step_values(target)],
        tmp_path / "advance.err",
    )
    try:
        child.expect(f"AT {target.value} ")
    finally:
        child.kill()

    out = run_to_end(RESUME_CHILD, [str(state_dir), PROJECT, STORY])
    resumed = json.loads(out.strip().splitlines()[-1])
    assert resumed == {
        "state": target.value,
        "seq": len(steps),
        "resume": target.value,
    }


# Criterion 6b: killed during an append loop; every line is whole and the state is the last whole record.


def test_kill_during_an_append_loop_leaves_whole_lines_and_the_last_whole_state(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    path = job_file(state_dir)
    child = Child(
        NOTE_LOOP_CHILD,
        [str(state_dir), PROJECT, STORY, *step_values(State.BUILDING)],
        tmp_path / "loop.err",
    )
    try:
        child.expect("LOOP 40")
    finally:
        child.kill()

    # Everything before the last newline is whole lines; anything after it is a torn tail.
    head, _, _torn_tail = path.read_bytes().rpartition(b"\n")
    whole = [json.loads(line) for line in head.split(b"\n")]
    assert len(whole) >= 45, "the child printed LOOP 40 only after 40 durable notes"
    assert [record["seq"] for record in whole] == list(range(1, len(whole) + 1))
    assert all(record["state"] == State.BUILDING.value for record in whole[4:])

    with FileJobStore(state_dir, PROJECT) as store:
        current = store.current(STORY)
        assert current is not None
        assert (current.seq, current.state) == (len(whole), State.BUILDING)
        appended = store.advance(STORY, State.GATING, reason=REASON)

    assert appended.seq == len(whole) + 1
    lines = parse_lines(path.read_bytes())
    assert [line["seq"] for line in lines] == list(range(1, len(whole) + 2))


# Criterion 6c: the lock is one per folder, dies with the process, and is refused in another process.


def open_store(state_dir: Path) -> None:
    with FileJobStore(state_dir, PROJECT):
        pass


def test_second_store_in_the_same_process_is_refused(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT), pytest.raises(RunnerBusyError):
        open_store(state_dir)


def test_second_runner_in_another_process_is_refused_while_the_first_lives(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    holder = Child(
        LOCK_HOLDER_CHILD, [str(state_dir), PROJECT], tmp_path / "holder.err"
    )
    try:
        holder.expect("HELD")
        out = run_to_end(SECOND_RUNNER_CHILD, [str(state_dir), PROJECT])
    finally:
        holder.kill()
    assert out.strip() == "BUSY"


def test_the_lock_is_per_state_folder(tmp_path: Path) -> None:
    holder = Child(
        LOCK_HOLDER_CHILD,
        [str(tmp_path / "state"), PROJECT],
        tmp_path / "holder.err",
    )
    try:
        holder.expect("HELD")
        out = run_to_end(SECOND_RUNNER_CHILD, [str(tmp_path / "other"), PROJECT])
    finally:
        holder.kill()
    assert out.strip() == "GOT"


def test_the_lock_is_free_after_the_holder_is_killed(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    holder = Child(
        LOCK_HOLDER_CHILD, [str(state_dir), PROJECT], tmp_path / "holder.err"
    )
    try:
        holder.expect("HELD")
    finally:
        holder.kill()

    open_store(state_dir)
    out = run_to_end(SECOND_RUNNER_CHILD, [str(state_dir), PROJECT])
    assert out.strip() == "GOT"
