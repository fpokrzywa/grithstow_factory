"""S0-3 criteria 1 to 3 and 7: transitions, reasons, attempts, notes, unfinished, history.

Assumptions (to log in DECISIONS.md):
- FileJobStore(state_dir, project) is a context manager; entering it takes the state-folder lock.
- A job starts with advance(story_id, State.QUEUED, reason=...); no other first record is allowed.
- A refused transition raises IllegalTransitionError and writes nothing.
- A missing reason (BLOCKED, BLOCKED -> READY, re-entry to BUILDING) raises IllegalTransitionError
  or ValueError, and writes nothing. The contract names no type for it.
- Re-entry to BUILDING means any entry after the first one (attempt 1 or more), whatever state it is from.
- note(story_id, **fields) appends a record with the same state and attempt; it is not a transition.
- Every advance here passes a non-empty reason, so no test depends on whether a plain step needs one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from job_support import (
    PROJECT,
    REASON,
    STORY,
    UNFINISHED,
    drive,
    job_file,
    path_to,
    snapshot,
)

from grithstow.jobs import TRANSITIONS, FileJobStore, IllegalTransitionError, State

REFUSED_WITHOUT_REASON: tuple[type[Exception], ...] = (
    IllegalTransitionError,
    ValueError,
)
ALL_PAIRS: tuple[tuple[State, State], ...] = tuple(
    (src, dst) for src in State for dst in State
)
LEGAL_PAIRS: tuple[tuple[State, State], ...] = tuple(
    (src, dst) for src, dst in ALL_PAIRS if dst in TRANSITIONS[src]
)
ILLEGAL_PAIRS: tuple[tuple[State, State], ...] = tuple(
    pair for pair in ALL_PAIRS if pair not in LEGAL_PAIRS
)
NON_QUEUED: tuple[State, ...] = tuple(s for s in State if s is not State.QUEUED)
BUILD_REENTRY_SOURCES: tuple[State, ...] = (
    State.BUILDING,
    State.GATING,
    State.AWAITING_CI,
    State.REVIEWING,
    State.IN_QUEUE,
)
# Each route enters BUILDING four times, so the fifth entry is the refused one.
FOUR_BUILD_ROUTES: tuple[tuple[State, ...], ...] = (
    (
        State.QUEUED,
        State.READY,
        State.PREPARING,
        State.WRITING_TESTS,
        State.BUILDING,
        State.BUILDING,
        State.BUILDING,
        State.BUILDING,
    ),
    (
        State.QUEUED,
        State.READY,
        State.PREPARING,
        State.WRITING_TESTS,
        State.BUILDING,
        State.GATING,
        State.BUILDING,
        State.GATING,
        State.BUILDING,
        State.GATING,
        State.BUILDING,
    ),
)
# Each step with the attempt the record must carry after it.
ATTEMPT_STEPS: tuple[tuple[State, int], ...] = (
    (State.QUEUED, 0),
    (State.READY, 0),
    (State.PREPARING, 0),
    (State.WRITING_TESTS, 0),
    (State.WRITING_TESTS, 0),
    (State.BUILDING, 1),
    (State.BUILDING, 2),
    (State.GATING, 2),
    (State.BUILDING, 3),
    (State.GATING, 3),
    (State.PUBLISHING, 3),
    (State.AWAITING_CI, 3),
    (State.BUILDING, 4),
)


def pair_id(pair: tuple[State, State]) -> str:
    return f"{pair[0].value}-to-{pair[1].value}"


def pair_ids(pairs: tuple[tuple[State, State], ...]) -> list[str]:
    return [pair_id(pair) for pair in pairs]


# Criterion 1: every (from, to) pair against the transitions table.


def test_all_144_pairs_are_partitioned_by_the_table() -> None:
    assert len(ALL_PAIRS) == 144
    assert len(LEGAL_PAIRS) + len(ILLEGAL_PAIRS) == 144
    assert len(LEGAL_PAIRS) == sum(len(targets) for targets in TRANSITIONS.values())


@pytest.mark.parametrize(("src", "dst"), list(LEGAL_PAIRS), ids=pair_ids(LEGAL_PAIRS))
def test_legal_step_advances_and_appends_exactly_one_record(
    tmp_path: Path, src: State, dst: State
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        previous = drive(store, STORY, path_to(src))
        path = job_file(state_dir)
        before = path.read_bytes()
        record = store.advance(STORY, dst, reason=REASON)
        after = path.read_bytes()
    assert record.state is dst
    assert record.seq == previous.seq + 1
    assert after.startswith(before)
    appended = after[len(before) :]
    assert appended.endswith(b"\n")
    assert appended.count(b"\n") == 1


@pytest.mark.parametrize(
    ("src", "dst"), list(ILLEGAL_PAIRS), ids=pair_ids(ILLEGAL_PAIRS)
)
def test_illegal_step_is_refused_and_the_file_is_byte_identical(
    tmp_path: Path, src: State, dst: State
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, path_to(src))
        path = job_file(state_dir)
        before = path.read_bytes()
        with pytest.raises(IllegalTransitionError):
            store.advance(STORY, dst, reason=REASON)
        assert path.read_bytes() == before
        current = store.current(STORY)
    assert current is not None
    assert current.state is src


# Criterion 2: the first record is queued; reasons are required where the contract says so.


@pytest.mark.parametrize("state", NON_QUEUED, ids=[s.value for s in NON_QUEUED])
def test_first_record_must_be_queued(tmp_path: Path, state: State) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        with pytest.raises(IllegalTransitionError):
            store.advance(STORY, state, reason=REASON)
        assert store.current(STORY) is None
    assert snapshot(job_file(state_dir)) in (None, b"")


def test_unknown_story_in_another_project_cannot_be_advanced(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, (State.QUEUED,))
    with FileJobStore(state_dir, "otherproject") as other:
        with pytest.raises(IllegalTransitionError):
            other.advance(STORY, State.READY, reason=REASON)
        assert other.current(STORY) is None


def test_blocked_without_a_reason_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, (State.QUEUED, State.READY))
        path = job_file(state_dir)
        before = path.read_bytes()
        with pytest.raises(REFUSED_WITHOUT_REASON):
            store.advance(STORY, State.BLOCKED, reason="")
        assert path.read_bytes() == before


def test_blocked_with_a_reason_records_it(tmp_path: Path) -> None:
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        drive(store, STORY, (State.QUEUED, State.READY))
        record = store.advance(STORY, State.BLOCKED, reason="dependency not merged")
    assert record.state is State.BLOCKED
    assert record.reason == "dependency not merged"


def test_unblocking_without_a_reason_is_refused(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        store.advance(STORY, State.QUEUED, reason="imported")
        store.advance(STORY, State.BLOCKED, reason="dependency not merged")
        path = job_file(state_dir)
        before = path.read_bytes()
        with pytest.raises(REFUSED_WITHOUT_REASON):
            store.advance(STORY, State.READY, reason="")
        assert path.read_bytes() == before
        record = store.advance(STORY, State.READY, reason="human cleared it")
    assert record.state is State.READY


def test_building_again_after_unblocking_needs_a_reason(tmp_path: Path) -> None:
    # A re-entry by way of BLOCKED, READY and WRITING_TESTS is still a re-entry.
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(
            store,
            STORY,
            (
                *path_to(State.BUILDING),
                State.BLOCKED,
                State.READY,
                State.PREPARING,
                State.WRITING_TESTS,
            ),
        )
        before = job_file(state_dir).read_bytes()
        for empty in ("", "  "):
            with pytest.raises(REFUSED_WITHOUT_REASON):
                store.advance(STORY, State.BUILDING, reason=empty)
        assert job_file(state_dir).read_bytes() == before
        record = store.advance(STORY, State.BUILDING, reason=REASON)
    assert record.attempt == 2


def test_the_first_build_needs_no_reason(tmp_path: Path) -> None:
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        drive(store, STORY, path_to(State.WRITING_TESTS))
        record = store.advance(STORY, State.BUILDING, reason="")
    assert record.attempt == 1


@pytest.mark.parametrize(
    "src", BUILD_REENTRY_SOURCES, ids=[s.value for s in BUILD_REENTRY_SOURCES]
)
def test_building_reentry_without_a_reason_is_refused(
    tmp_path: Path, src: State
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, path_to(src))
        path = job_file(state_dir)
        before = path.read_bytes()
        with pytest.raises(REFUSED_WITHOUT_REASON):
            store.advance(STORY, State.BUILDING, reason="")
        assert path.read_bytes() == before
        record = store.advance(
            STORY, State.BUILDING, reason="reviewer asked for changes"
        )
    assert record.state is State.BUILDING


# Criterion 3: attempts, the fifth build entry, and notes.


def test_attempt_is_zero_before_the_first_build(tmp_path: Path) -> None:
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        records = [
            store.advance(STORY, step, reason=REASON)
            for step in path_to(State.WRITING_TESTS)
        ]
    assert [record.attempt for record in records] == [0, 0, 0, 0]


def test_attempt_rises_by_one_on_each_entry_to_building(tmp_path: Path) -> None:
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        for step, expected in ATTEMPT_STEPS:
            record = store.advance(STORY, step, reason=REASON)
            assert record.attempt == expected, f"entry to {step.value}"


@pytest.mark.parametrize("route", FOUR_BUILD_ROUTES, ids=["self_loop", "via_gating"])
def test_fifth_build_entry_is_refused_and_writes_nothing(
    tmp_path: Path, route: tuple[State, ...]
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, STORY, route)
        path = job_file(state_dir)
        before = path.read_bytes()
        with pytest.raises(IllegalTransitionError):
            store.advance(STORY, State.BUILDING, reason=REASON)
        assert path.read_bytes() == before
        current = store.current(STORY)
        assert current is not None
        assert (current.state, current.attempt) == (State.BUILDING, 4)
        blocked = store.advance(STORY, State.BLOCKED, reason="attempt cap reached")
    assert blocked.state is State.BLOCKED
    assert blocked.attempt == 4


@pytest.mark.parametrize("state", list(State), ids=[s.value for s in State])
def test_note_keeps_state_and_attempt_and_is_not_a_transition(
    tmp_path: Path, state: State
) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        previous = drive(store, STORY, path_to(state))
        path = job_file(state_dir)
        before = path.read_bytes()
        noted = store.note(STORY, child_pid=4321)
        after = path.read_bytes()
    assert noted.state is state
    assert noted.attempt == previous.attempt
    assert noted.seq == previous.seq + 1
    assert noted.child_pid == 4321
    assert after.startswith(before)
    assert after[len(before) :].count(b"\n") == 1


def test_repeated_notes_do_not_count_as_build_entries(tmp_path: Path) -> None:
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        drive(store, STORY, path_to(State.BUILDING))
        store.note(STORY, child_pid=1)
        store.note(STORY, child_pid=2)
        record = store.advance(STORY, State.GATING, reason=REASON)
    assert record.state is State.GATING
    assert record.attempt == 1


# Criterion 7: unfinished, history, and two stories side by side.


def test_unfinished_lists_exactly_the_jobs_not_queued_in_queue_blocked_or_merged(
    tmp_path: Path,
) -> None:
    plan: dict[str, State] = {
        "A-1": State.READY,
        "A-2": State.QUEUED,
        "A-3": State.BLOCKED,
        "A-4": State.MERGED,
        "A-5": State.IN_QUEUE,
        "A-6": State.BUILDING,
        "A-7": State.REVIEWING,
        "A-8": State.PUBLISHING,
    }
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        assert store.unfinished() == ()
        for story_id, state in plan.items():
            drive(store, story_id, path_to(state))
        listed = store.unfinished()
        again = store.unfinished()
    assert isinstance(listed, tuple)
    assert {record.story_id for record in listed} == {"A-1", "A-6", "A-7", "A-8"}
    assert all(record.state in UNFINISHED for record in listed)
    assert all(plan[record.story_id] is record.state for record in listed)
    assert listed == again
    with FileJobStore(state_dir, PROJECT) as reopened:
        assert reopened.unfinished() == listed


def test_history_returns_every_record_in_order_including_notes(tmp_path: Path) -> None:
    with FileJobStore(tmp_path / "state", PROJECT) as store:
        drive(store, STORY, path_to(State.BUILDING))
        store.note(STORY, child_pid=7)
        drive(store, STORY, (State.GATING,))
        history = store.history(STORY)
    assert isinstance(history, tuple)
    assert [record.state for record in history] == [
        State.QUEUED,
        State.READY,
        State.PREPARING,
        State.WRITING_TESTS,
        State.BUILDING,
        State.BUILDING,
        State.GATING,
    ]
    assert [record.seq for record in history] == [1, 2, 3, 4, 5, 6, 7]


def test_two_stories_do_not_affect_each_other(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    with FileJobStore(state_dir, PROJECT) as store:
        drive(store, "A-1", path_to(State.WRITING_TESTS))
        drive(store, "B-1", path_to(State.READY))
        b_path = job_file(state_dir, story_id="B-1")
        b_before = b_path.read_bytes()
        b_history_before = store.history("B-1")
        for _ in range(4):
            store.advance("A-1", State.BUILDING, reason=REASON)
        with pytest.raises(IllegalTransitionError):
            store.advance("A-1", State.BUILDING, reason=REASON)
        assert b_path.read_bytes() == b_before
        assert store.history("B-1") == b_history_before
        b_now = store.current("B-1")
        assert b_now is not None
        assert (b_now.state, b_now.attempt) == (State.READY, 0)
        build = drive(
            store, "B-1", (State.PREPARING, State.WRITING_TESTS, State.BUILDING)
        )
    assert build.attempt == 1
