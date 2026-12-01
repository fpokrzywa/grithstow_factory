"""S0-3 criteria 4 and 5: storage layout, unsafe ids, torn tail, corrupt middle lines.

Assumptions (to log in DECISIONS.md):
- The job file is <state_dir>/<project>/<story_id>.jsonl. The lock file, if any, may sit elsewhere in
  state_dir; these tests only require that no other job file appears.
- An unsafe project raises ValueError before anything is created. An unsafe story_id raises ValueError from
  advance and creates nothing; the open store has already made its state folder and lock.
- A torn tail is a final line with no newline, or a final line that does not parse. It is dropped on read
  and truncated before the next append. Earlier records are kept.
- A bad line that is not the last one raises StateCorruptError from current, history and advance, and nothing
  is written. Each record line carries every JobRecord field.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from job_support import (
    PROJECT,
    REASON,
    STORY,
    drive,
    edit_line,
    job_file,
    parse_lines,
    path_to,
    record_line,
    split_lines,
    tree,
)

from grithstow.jobs import FileJobStore, State, StateCorruptError

UNSAFE_STORY_IDS: tuple[str, ...] = (
    "../x",
    "a/b",
    "CON.1-1",
    "",
    "..\\x",
    "a\\b",
    "..",
)
UNSAFE_PROJECTS: tuple[str, ...] = ("../p", "a/b", "", "CON", "..\\p")
TORN_TAIL_NAMES: tuple[str, ...] = (
    "partial_json",
    "whole_record_without_newline",
    "unparsable_line_with_newline",
    "partial_json_with_newline",
)
CORRUPT_CASES: tuple[tuple[str, State], ...] = (
    ("garbage_middle_line", State.PUBLISHING),
    ("seq_gap", State.PUBLISHING),
    ("repeated_seq", State.PUBLISHING),
    ("wrong_project", State.PUBLISHING),
    ("wrong_story_id", State.PUBLISHING),
    ("illegal_recorded_transition", State.READY),
)


# A refused id raises ValueError (the contract names no type); the message is not asserted.
REFUSED_ID: tuple[type[Exception], ...] = (ValueError,)


def written_job(state_dir: Path, target: State) -> bytes:
    """Write a job up to target in state_dir and return its file bytes."""
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, path_to(target))
    return job_file(state_dir).read_bytes()


def open_and_queue(state_dir: Path, project: str, story_id: str) -> None:
    with FileJobStore(state_dir, project) as store:
        store.advance(story_id, State.QUEUED, reason=REASON)


def read_current(state_dir: Path) -> None:
    with FileJobStore(state_dir, PROJECT) as store:
        store.current(STORY)


def read_history(state_dir: Path) -> None:
    with FileJobStore(state_dir, PROJECT) as store:
        store.history(STORY)


def advance_on(state_dir: Path, to: State) -> None:
    with FileJobStore(state_dir, PROJECT) as store:
        store.advance(STORY, to, reason=REASON)


def torn_file(name: str, good: bytes, next_job: bytes) -> bytes:
    """The good records followed by one torn final line, chosen by name."""
    if name == "partial_json":
        return good + b'{"schema_version": 1, "seq": 6, "at": "2026-11-2'
    if name == "whole_record_without_newline":
        return good + split_lines(next_job)[-1].rstrip(b"\n")
    if name == "unparsable_line_with_newline":
        return good + b"not a record\n"
    if name == "partial_json_with_newline":
        return good + b'{"seq": 6, "st\n'
    raise AssertionError(f"unknown torn tail {name}")


def corrupt_file(name: str, good_lines: list[bytes]) -> bytes:
    """A job file with one bad line that is not the last, chosen by name."""
    lines = list(good_lines)
    if name == "garbage_middle_line":
        lines[2] = b"not json\n"
    elif name == "seq_gap":
        del lines[1]
    elif name == "repeated_seq":
        lines[2] = lines[1]
    elif name == "wrong_project":
        lines[2] = edit_line(lines[2], project="otherproject")
    elif name == "wrong_story_id":
        lines[2] = edit_line(lines[2], story_id="S0-9")
    elif name == "illegal_recorded_transition":
        lines = [
            record_line(1, State.QUEUED),
            record_line(2, State.READY),
            record_line(3, State.BUILDING, attempt=1),
            record_line(4, State.BLOCKED),
        ]
    else:
        raise AssertionError(f"unknown corruption {name}")
    return b"".join(lines)


# Criterion 4: storage layout and refused ids.


def test_job_file_has_one_json_object_per_line_with_schema_version_and_seq(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, path_to(State.GATING))
        store.note(STORY, child_pid=99)
    data = job_file(state_dir).read_bytes()
    lines = parse_lines(data)
    assert b"\n\n" not in data
    assert len(lines) == 7
    assert [line["seq"] for line in lines] == [1, 2, 3, 4, 5, 6, 7]
    state_values = {state.value for state in State}
    for line in lines:
        assert isinstance(line["schema_version"], int)
        assert line["project"] == PROJECT
        assert line["story_id"] == STORY
        assert line["state"] in state_values
    assert lines[-1]["state"] == State.GATING.value
    assert lines[-1]["child_pid"] == 99


def test_job_lives_at_state_dir_project_story_and_no_other_job_file_is_created(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, path_to(State.READY))
    assert (state_dir / PROJECT).is_dir()
    assert job_file(state_dir).is_file()
    job_files = {path for path in tree(state_dir) if path.endswith(".jsonl")}
    assert job_files == {f"{PROJECT}/{STORY}.jsonl"}


@pytest.mark.parametrize("story_id", list(UNSAFE_STORY_IDS), ids=list(UNSAFE_STORY_IDS))
def test_unsafe_story_id_is_refused_and_creates_nothing(
    tmp_path: Path, story_id: str
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        before = tree(tmp_path)
        with pytest.raises(REFUSED_ID):
            store.advance(story_id, State.QUEUED, reason=REASON)
        assert tree(tmp_path) == before
    assert not (state_dir / PROJECT).exists()


@pytest.mark.parametrize("project", list(UNSAFE_PROJECTS), ids=list(UNSAFE_PROJECTS))
def test_unsafe_project_is_refused_and_creates_nothing(
    tmp_path: Path, project: str
) -> None:
    before = tree(tmp_path)
    with pytest.raises(REFUSED_ID):
        open_and_queue(tmp_path / "state", project, STORY)
    assert tree(tmp_path) == before


def test_absolute_story_id_is_refused_and_creates_nothing(tmp_path: Path) -> None:
    outside = tmp_path / "outside" / "job"
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        before = tree(tmp_path)
        with pytest.raises(REFUSED_ID):
            store.advance(str(outside), State.QUEUED, reason=REASON)
        assert tree(tmp_path) == before
    assert not outside.parent.exists()


# Criterion 5a: a torn tail is dropped on read and truncated before the next append.


@pytest.mark.parametrize("name", list(TORN_TAIL_NAMES), ids=list(TORN_TAIL_NAMES))
def test_torn_tail_is_dropped_on_read_and_truncated_before_the_next_append(
    tmp_path: Path, name: str
) -> None:
    state_dir = tmp_path / "state"
    good = written_job(state_dir, State.BUILDING)
    next_job = written_job(tmp_path / "scratch", State.GATING)
    job_file(state_dir).write_bytes(torn_file(name, good, next_job))

    with FileJobStore(state_dir, PROJECT) as store:
        current = store.current(STORY)
        assert current is not None
        assert (current.state, current.seq) == (State.BUILDING, 5)
        appended = store.advance(STORY, State.GATING, reason=REASON)

    assert appended.seq == 6
    data = job_file(state_dir).read_bytes()
    assert data.startswith(good)
    lines = parse_lines(data)
    assert [line["seq"] for line in lines] == [1, 2, 3, 4, 5, 6]
    assert lines[-1]["state"] == State.GATING.value


# Criterion 5b: a bad line that is not the last one is never guessed or repaired.


@pytest.mark.parametrize(
    ("name", "to"), list(CORRUPT_CASES), ids=[c[0] for c in CORRUPT_CASES]
)
def test_bad_middle_line_raises_state_corrupt_and_writes_nothing(
    tmp_path: Path, name: str, to: State
) -> None:
    state_dir = tmp_path / "state"
    good_lines = split_lines(written_job(state_dir, State.GATING))
    bad = corrupt_file(name, good_lines)
    path = job_file(state_dir)
    path.write_bytes(bad)

    with pytest.raises(StateCorruptError):
        read_current(state_dir)
    with pytest.raises(StateCorruptError):
        read_history(state_dir)
    with pytest.raises(StateCorruptError):
        advance_on(state_dir, to)
    assert path.read_bytes() == bad
