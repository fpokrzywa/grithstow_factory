"""S0-10 review 1: the two blocking findings, as tests (from the reviewer's reproductions).

1. A restart after a kill between a rate-limited writer's receipt and its state record must
   come to rest: no endless re-entry of WRITING_TESTS on the same saved receipt.
2. A person who unblocks a story after committing a fix on its branch must not lose it:
   the loop adopts a branch head that descends from the recorded head, and blocks with a
   reason instead of resetting when the worktree holds uncommitted changes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from loop_kit import build_world, git, human_ready, scenario, ticket_spec

from grithstow import loop as loop_mod
from grithstow.jobs import FileJobStore, State

_ADVANCE_LIMIT = 200
_LOG = "_log"  # the loop's own ledger write, where the kill is simulated


class _KilledError(BaseException):
    """Stands for the process being killed: nothing in the loop may catch it."""


def test_a_restart_after_a_kill_between_writer_receipts_comes_to_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = {
        "D-1": {
            "test_writer": [{"status": "rate_limited"}, {"status": "rate_limited"}, {}]
        }
    }
    world = build_world(tmp_path, scenario([ticket_spec("D-1")], script))
    original_log = getattr(loop_mod.RunLoop, _LOG)
    seen: list[str] = []

    def killing_log(self: Any, row: Any) -> None:
        if row.role == "test_writer":
            seen.append(row.model)
            if len(seen) == 2:
                raise _KilledError
        original_log(self, row)

    monkeypatch.setattr(loop_mod.RunLoop, _LOG, killing_log)
    with pytest.raises(_KilledError):
        world.run_in_process()
    monkeypatch.setattr(loop_mod.RunLoop, _LOG, original_log)

    calls = {"n": 0}
    original_advance = FileJobStore.advance

    def counting_advance(
        self: FileJobStore, story_id: str, to: State, *, reason: str, **fields: Any
    ) -> Any:
        calls["n"] += 1
        if calls["n"] > _ADVANCE_LIMIT:
            raise _KilledError
        return original_advance(self, story_id, to, reason=reason, **fields)

    monkeypatch.setattr(FileJobStore, "advance", counting_advance)
    world.run_in_process()  # must return: the loop comes to rest

    assert calls["n"] <= _ADVANCE_LIMIT
    record = world.states()["D-1"]
    assert record is not None
    assert record.state in (State.BLOCKED, State.IN_QUEUE), record.state
    if record.state is State.BLOCKED:
        assert record.reason.strip()


def _blocked_with_worktree(tmp_path: Path) -> tuple[Any, Path]:
    script = {"D-1": {"builder": [{"status": "policy_violation"}, {}]}}
    world = build_world(tmp_path, scenario([ticket_spec("D-1")], script))
    world.run_in_process()
    assert world.state_of("D-1") is State.BLOCKED
    record = world.states()["D-1"]
    assert record is not None and record.worktree is not None
    return world, Path(record.worktree)


def test_a_person_commit_made_before_unblocking_stays_on_the_story_branch(
    tmp_path: Path,
) -> None:
    world, wt = _blocked_with_worktree(tmp_path)
    (wt / "src" / "dummy").mkdir(parents=True, exist_ok=True)
    (wt / "src" / "dummy" / "person_fix.py").write_text("FIX = 1\n", encoding="utf-8")
    git(wt, "add", "src/dummy/person_fix.py")
    git(
        wt,
        "-c",
        "user.name=p",
        "-c",
        "user.email=p@example.invalid",
        "commit",
        "-q",
        "-m",
        "person fix",
    )
    person_head = git(wt, "rev-parse", "HEAD").strip()

    human_ready(world, "D-1", "fixed by hand and committed")
    world.run_in_process()

    branches = git(wt, "branch", "--contains", person_head, "--format=%(refname:short)")
    assert "story/D-1" in branches.split(), "the person's commit left the story branch"
    assert (wt / "src" / "dummy" / "person_fix.py").read_text(encoding="utf-8") == (
        "FIX = 1\n"
    )


def test_uncommitted_changes_after_unblocking_block_with_a_reason_and_stay(
    tmp_path: Path,
) -> None:
    world, wt = _blocked_with_worktree(tmp_path)
    (wt / "src" / "dummy").mkdir(parents=True, exist_ok=True)
    edit = wt / "src" / "dummy" / "person_edit.py"
    edit.write_text("EDIT = 1\n", encoding="utf-8")
    head = git(wt, "rev-parse", "HEAD").strip()

    human_ready(world, "D-1", "edited by hand")
    world.run_in_process()

    record = world.states()["D-1"]
    assert record is not None
    assert record.state is State.BLOCKED
    assert record.reason.strip()
    assert edit.read_text(encoding="utf-8") == "EDIT = 1\n", (
        "the person's edit was lost"
    )
    assert git(wt, "rev-parse", "HEAD").strip() == head
