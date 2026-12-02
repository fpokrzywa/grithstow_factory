# Job state (S0-3)
A state names the step that is owed. Resume means: redo the step the last record names.

```python
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class State(StrEnum):
    QUEUED = "queued"  # imported; dependencies not merged or not planned
    READY = "ready"
    PREPARING = "preparing"  # create worktree and environment
    WRITING_TESTS = "writing_tests"
    BUILDING = "building"
    GATING = "gating"  # local T0 gates, before anything is pushed
    PUBLISHING = "publishing"  # push the story branch, open or update the one PR
    AWAITING_CI = "awaiting_ci"
    REVIEWING = "reviewing"
    IN_QUEUE = "in_queue"  # Freddie's queue (product) or the integrator's (factory)
    MERGED = "merged"
    BLOCKED = "blocked"


S = State
TRANSITIONS: Mapping[State, frozenset[State]] = {
    S.QUEUED: frozenset({S.READY, S.BLOCKED}),
    S.READY: frozenset({S.PREPARING, S.BLOCKED}),
    S.PREPARING: frozenset({S.WRITING_TESTS, S.BLOCKED}),
    S.WRITING_TESTS: frozenset({S.WRITING_TESTS, S.BUILDING, S.BLOCKED}),
    S.BUILDING: frozenset({S.BUILDING, S.GATING, S.BLOCKED}),
    S.GATING: frozenset({S.PUBLISHING, S.BUILDING, S.BLOCKED}),
    S.PUBLISHING: frozenset({S.AWAITING_CI, S.BLOCKED}),
    S.AWAITING_CI: frozenset({S.REVIEWING, S.BUILDING, S.BLOCKED}),
    S.REVIEWING: frozenset({S.IN_QUEUE, S.BUILDING, S.BLOCKED}),
    S.IN_QUEUE: frozenset({S.MERGED, S.BUILDING, S.BLOCKED}),
    S.BLOCKED: frozenset({S.READY}),  # human only, reason required
    S.MERGED: frozenset(),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class JobRecord:
    schema_version: int
    seq: int  # previous seq + 1
    at: str
    project: str
    story_id: str
    state: State
    attempt: int  # 0 before the first build; +1 on every entry to BUILDING; max 4
    reason: str  # non-empty for BLOCKED, BLOCKED -> READY and BUILDING re-entry
    base_sha: str | None = None
    head_sha: str | None = None  # last host-made commit
    worktree: str | None = None
    pr: str | None = None
    built_by: tuple[str, ...] = ()  # every vendor that contributed code
    child_pid: int | None = None
    child_started: str | None = None


class IllegalTransitionError(Exception): ...


class StateCorruptError(Exception): ...


class JobStore(Protocol):
    def current(self, story_id: str) -> JobRecord | None: ...
    def advance(
        self, story_id: str, to: State, *, reason: str, **fields: object
    ) -> JobRecord: ...
    def note(
        self, story_id: str, **fields: object
    ) -> JobRecord: ...  # same state, e.g. child_pid
    def unfinished(
        self,
    ) -> tuple[JobRecord, ...]: ...  # not QUEUED, IN_QUEUE, BLOCKED or MERGED
    def history(self, story_id: str) -> tuple[JobRecord, ...]: ...
```

- Storage: `<state_dir>/<project>/<story_id>.jsonl`, append-only, one whole record per line, flush and fsync per append. The last valid line is the state; there is no second file to disagree with it.
- The first record of a job must be `queued`. `note` appends a record with the same state and attempt; it is not a transition.
- Torn tail (no final newline, or an unparsable last line): drop it and truncate before the next append. A bad line anywhere else raises `StateCorruptError`; nothing is guessed or repaired.
- An illegal transition raises `IllegalTransitionError` and writes nothing. A fifth entry to `BUILDING` is illegal; the caller moves to `BLOCKED`.
- One runner per state folder, held by an OS file lock that dies with the process (`msvcrt` on Windows, `fcntl` elsewhere). `state_dir` is never inside a worktree or committed.

Resume by state. First stop `child_pid` if its start time still matches, then:

| State | Redo is safe because |
|---|---|
| ready | nothing has happened yet |
| preparing | an existing worktree on the right branch is reused |
| writing_tests, building | the worktree is reset to `head_sha` (that worktree only) and the step runs again; a killed build counts toward the 4 attempts and is logged `error`, but does not escalate the tier |
| gating | pure read of `head_sha` |
| publishing | the PR is looked up by head branch and created only if absent |
| awaiting_ci | poll |
| reviewing | a verdict already posted for this `head_sha` is reused |
