"""Helpers shared by the S0-3 job state tests (tests/jobs/test_job_*.py).

Nothing in this module is a test. It drives a FileJobStore through legal steps,
reads the job file as bytes, and writes hand-made lines for the corruption cases.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from grithstow.jobs import FileJobStore, JobRecord, State

PROJECT = "linnake"
STORY = "S0-3"
REASON = "test step"
SRC: Path = Path(__file__).resolve().parents[2] / "src"

# The longest legal route from a new job, QUEUED through MERGED.
CANONICAL_PATH: tuple[State, ...] = (
    State.QUEUED,
    State.READY,
    State.PREPARING,
    State.WRITING_TESTS,
    State.BUILDING,
    State.GATING,
    State.PUBLISHING,
    State.AWAITING_CI,
    State.REVIEWING,
    State.IN_QUEUE,
    State.MERGED,
)

# Contract: unfinished means every state except QUEUED, IN_QUEUE, BLOCKED and MERGED.
UNFINISHED: tuple[State, ...] = tuple(
    state
    for state in State
    if state not in {State.QUEUED, State.IN_QUEUE, State.BLOCKED, State.MERGED}
)


def path_to(target: State) -> tuple[State, ...]:
    """The legal steps that take a new job to target, starting with queued."""
    if target is State.BLOCKED:
        return (State.QUEUED, State.BLOCKED)
    return CANONICAL_PATH[: CANONICAL_PATH.index(target) + 1]


def drive(store: FileJobStore, story_id: str, steps: tuple[State, ...]) -> JobRecord:
    """Advance through steps with a non-empty reason; return the last record."""
    records = [store.advance(story_id, step, reason=REASON) for step in steps]
    return records[-1]


def job_file(state_dir: Path, project: str = PROJECT, story_id: str = STORY) -> Path:
    return state_dir / project / f"{story_id}.jsonl"


def snapshot(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


def tree(root: Path) -> set[str]:
    """Every path under root, relative and POSIX-style, files and folders alike."""
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


def split_lines(data: bytes) -> list[bytes]:
    """Split a job file into its lines, each keeping its newline."""
    return [line + b"\n" for line in data.split(b"\n")[:-1]]


def parse_lines(data: bytes) -> list[dict[str, Any]]:
    """Every line must be one whole JSON object, and the file must end with a newline."""
    assert data.endswith(b"\n"), "the job file must end with a newline"
    records: list[dict[str, Any]] = []
    for raw in data.split(b"\n")[:-1]:
        obj: object = json.loads(raw)
        assert isinstance(obj, dict), f"line is not a JSON object: {raw!r}"
        records.append(cast(dict[str, Any], obj))
    return records


def record_line(
    seq: int,
    state: State,
    *,
    attempt: int = 0,
    reason: str = REASON,
    story_id: str = STORY,
    project: str = PROJECT,
) -> bytes:
    """One hand-made record line with every JobRecord field present."""
    record = JobRecord(
        schema_version=1,
        seq=seq,
        at="2026-11-25T09:00:00Z",
        project=project,
        story_id=story_id,
        state=state,
        attempt=attempt,
        reason=reason,
    )
    return (json.dumps(asdict(record)) + "\n").encode("utf-8")


def edit_line(line: bytes, **changes: object) -> bytes:
    """A copy of one record line with some fields replaced."""
    obj = cast(dict[str, Any], json.loads(line))
    obj.update(changes)
    return (json.dumps(obj) + "\n").encode("utf-8")
