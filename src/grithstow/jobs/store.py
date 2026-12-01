from __future__ import annotations

import errno
import json
import os
import re
import sys
from dataclasses import asdict, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Self, cast

from .model import (
    TRANSITIONS,
    IllegalTransitionError,
    JobRecord,
    State,
    StateCorruptError,
)

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

_RECORD_KEYS = frozenset(field.name for field in fields(JobRecord))
_OPTIONAL_TEXT = ("base_sha", "head_sha", "worktree", "pr", "child_started")
_METADATA = frozenset((*_OPTIONAL_TEXT, "built_by", "child_pid"))
_FINISHED = {State.QUEUED, State.IN_QUEUE, State.BLOCKED, State.MERGED}
_RESERVED = re.compile(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", re.IGNORECASE)


class RunnerBusyError(Exception):
    pass


def resume_step(record: JobRecord) -> State:
    return record.state


def _validate_name(name: str) -> None:
    if (
        not isinstance(cast("object", name), str)
        or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name)
        or name.endswith(".")
        or _RESERVED.fullmatch(name.split(".", 1)[0])
    ):
        raise ValueError(f"Unsafe job name: {name!r}")


def _unique_object(pairs: list[tuple[str, object]]) -> object:
    obj = dict(pairs)
    return obj if len(obj) == len(pairs) else object()


def _record(data: dict[str, object]) -> JobRecord:
    if (
        data.keys() != _RECORD_KEYS
        or any(
            type(data[key]) is not int for key in ("schema_version", "seq", "attempt")
        )
        or data["schema_version"] != 1
        or any(
            not isinstance(data[key], str)
            for key in ("at", "project", "story_id", "state", "reason")
        )
        or any(
            data[key] is not None and not isinstance(data[key], str)
            for key in _OPTIONAL_TEXT
        )
        or (data["child_pid"] is not None and type(data["child_pid"]) is not int)
    ):
        raise ValueError("Invalid job record fields")
    vendors = data["built_by"]
    if not isinstance(vendors, (tuple, list)):
        raise ValueError("Invalid built_by")
    vendors = tuple(cast("tuple[object, ...] | list[object]", vendors))
    if any(not isinstance(vendor, str) for vendor in vendors):
        raise ValueError("Invalid built_by")
    return JobRecord(
        schema_version=1,
        seq=cast("int", data["seq"]),
        at=cast("str", data["at"]),
        project=cast("str", data["project"]),
        story_id=cast("str", data["story_id"]),
        state=State(cast("str", data["state"])),
        attempt=cast("int", data["attempt"]),
        reason=cast("str", data["reason"]),
        base_sha=cast("str | None", data["base_sha"]),
        head_sha=cast("str | None", data["head_sha"]),
        worktree=cast("str | None", data["worktree"]),
        pr=cast("str | None", data["pr"]),
        built_by=cast("tuple[str, ...]", vendors),
        child_pid=data["child_pid"],
        child_started=cast("str | None", data["child_started"]),
    )


def _next_attempt(previous: JobRecord | None, to: State, reason: str) -> int:
    if previous is None:
        if to is State.QUEUED:
            return 0
        raise IllegalTransitionError("The first state must be queued")

    if to not in TRANSITIONS[previous.state]:
        raise IllegalTransitionError(f"Cannot advance from {previous.state} to {to}")
    if (
        to is State.BLOCKED
        or previous.state is State.BLOCKED
        or (to is State.BUILDING and previous.attempt > 0)
    ) and not reason.strip():
        raise IllegalTransitionError("A reason is required")
    attempt = previous.attempt + (to is State.BUILDING)
    if attempt > 4:
        raise IllegalTransitionError("Build attempt limit reached")
    return attempt


def _check_chain(record: JobRecord, previous: JobRecord | None) -> None:
    if (
        previous is not None
        and record.state is previous.state
        and record.attempt == previous.attempt
    ):
        # A note preserves the reason of the transition it annotates.
        if record.state is not State.WRITING_TESTS and record.reason != previous.reason:
            raise ValueError("A note must preserve the transition reason")
        return
    if record.attempt != _next_attempt(previous, record.state, record.reason):
        raise ValueError("Invalid attempt count")


class FileJobStore:
    def __init__(self, state_dir: Path, project: str) -> None:
        _validate_name(project)
        self._state_dir = state_dir
        self._project = project
        self._project_dir = state_dir / project
        self._lock: BinaryIO | None = None

    def __enter__(self) -> Self:
        if self._lock is not None:
            raise RunnerBusyError(self._state_dir)
        self._state_dir.mkdir(parents=True, exist_ok=True)
        lock = (self._state_dir / ".runner.lock").open("a+b")
        try:
            if sys.platform == "win32":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lock.close()
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise RunnerBusyError(self._state_dir) from exc
            raise
        self._lock = lock
        return self

    def __exit__(self, *exc: object) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def _require_open(self) -> None:
        if self._lock is None:
            raise RuntimeError("FileJobStore must be open")

    def _path(self, story_id: str) -> Path:
        _validate_name(story_id)
        self._require_open()
        return self._project_dir / f"{story_id}.jsonl"

    def _read(
        self, path: Path, story_id: str
    ) -> tuple[tuple[JobRecord, ...], int | None]:
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return (), None

        records: list[JobRecord] = []
        offset = 0
        lines = data.split(b"\n")
        for index, line in enumerate(lines[:-1]):
            try:
                decoded: object = json.loads(
                    line.decode("utf-8"), object_pairs_hook=_unique_object
                )
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                if index == len(lines) - 2 and not lines[-1]:
                    return tuple(records), offset
                raise StateCorruptError(
                    f"{path}: invalid JSON at line {index + 1}"
                ) from exc
            except (ValueError, RecursionError) as exc:
                raise StateCorruptError(
                    f"{path}: invalid JSON at line {index + 1}"
                ) from exc

            try:
                if not isinstance(decoded, dict):
                    raise ValueError("Expected a JSON object")
                record = _record(cast("dict[str, object]", decoded))
                if (
                    record.seq != index + 1
                    or record.project != self._project
                    or record.story_id != story_id
                ):
                    raise ValueError("Wrong sequence number or job identity")
                _check_chain(record, records[-1] if records else None)
            except (ValueError, IllegalTransitionError) as exc:
                raise StateCorruptError(
                    f"{path}: invalid record at line {index + 1}"
                ) from exc
            records.append(record)
            offset += len(line) + 1

        return tuple(records), offset if lines[-1] else None

    def history(self, story_id: str) -> tuple[JobRecord, ...]:
        return self._read(self._path(story_id), story_id)[0]

    def current(self, story_id: str) -> JobRecord | None:
        records = self.history(story_id)
        return records[-1] if records else None

    def unfinished(self) -> tuple[JobRecord, ...]:
        self._require_open()
        return tuple(
            record
            for path in sorted(self._project_dir.glob("*.jsonl"))
            if (record := self.current(path.stem)) is not None
            and record.state not in _FINISHED
        )

    def advance(
        self, story_id: str, to: State, *, reason: str, **fields: object
    ) -> JobRecord:
        path = self._path(story_id)
        if type(to) is not State or not isinstance(cast("object", reason), str):
            raise ValueError("Expected a State and a string reason")
        records, tail = self._read(path, story_id)
        previous = records[-1] if records else None
        attempt = _next_attempt(previous, to, reason)
        return self._append(path, tail, story_id, previous, to, attempt, reason, fields)

    def note(self, story_id: str, **fields: object) -> JobRecord:
        path = self._path(story_id)
        records, tail = self._read(path, story_id)
        if not records:
            raise IllegalTransitionError("Cannot annotate a job before it is queued")
        previous = records[-1]
        return self._append(
            path,
            tail,
            story_id,
            previous,
            previous.state,
            previous.attempt,
            previous.reason,
            fields,
        )

    def _append(
        self,
        path: Path,
        tail: int | None,
        story_id: str,
        previous: JobRecord | None,
        state: State,
        attempt: int,
        reason: str,
        updates: dict[str, object],
    ) -> JobRecord:
        if updates.keys() - _METADATA:
            raise ValueError("Only job metadata can be updated")
        data: dict[str, object] = (
            asdict(previous)
            if previous is not None
            else asdict(
                JobRecord(
                    schema_version=1,
                    seq=0,
                    at="",
                    project=self._project,
                    story_id=story_id,
                    state=state,
                    attempt=0,
                    reason="",
                )
            )
        )
        data.update(updates)
        data.update(
            seq=1 if previous is None else previous.seq + 1,
            at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            state=state.value,
            attempt=attempt,
            reason=reason,
        )
        record = _record(data)
        payload = (json.dumps(asdict(record)) + "\n").encode("utf-8")
        self._project_dir.mkdir(exist_ok=True)
        with path.open("ab") as file:
            if tail is not None:
                file.truncate(tail)
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        return record
