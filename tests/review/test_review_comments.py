"""S0-9: the verdict comment, its marker and its content limits (see review_kit.py)."""

from __future__ import annotations

import contextlib
from pathlib import Path

from review_kit import (
    BOTH,
    LIMIT,
    CrashError,
    CrashingStore,
    approve,
    forbidden_term,
    marker,
    open_rig,
    rnd,
    secret_shape,
)

from grithstow.agents import Vendor

CLAUDE_BUILT = frozenset({Vendor.CLAUDE})


def test_one_marked_comment_per_reviewer_and_head_sha(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        rig.review(rig.runners(), BOTH)
        comments = rig.comments()
        markers = [marker(comment) for comment in comments]
        assert len(markers) == 2
        assert len(set(markers)) == 2
        for vendor in ("claude", "codex"):
            mine = [m for m in markers if vendor in m]
            assert len(mine) == 1
            assert rig.head in mine[0]
        assert all("APPROVE" in comment for comment in comments)


def test_a_second_call_upserts_the_same_comment(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        rig.review(rig.runners(), CLAUDE_BUILT)
        before = rig.comments()
        rig.review(rig.runners(), CLAUDE_BUILT)
        after = rig.comments()
        assert len(before) == len(after) == 1
        assert marker(before[0]) == marker(after[0])


def test_a_new_commit_voids_the_earlier_approval(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        old_head = rig.head
        rig.review(rig.runners(), CLAUDE_BUILT)
        new_head = rig.new_commit()
        runners = rig.runners()
        verdicts = rig.review(runners, CLAUDE_BUILT)
        assert len(runners[Vendor.CODEX].calls) == 1
        assert [v.head_sha for v in verdicts] == [new_head]
        markers = [marker(comment) for comment in rig.comments()]
        assert len(markers) == 2
        assert sum(old_head in m for m in markers) == 1
        assert sum(new_head in m for m in markers) == 1


def test_a_crash_between_comment_and_job_note_ends_with_one_comment(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path) as rig:
        store = CrashingStore(rig.store)
        with contextlib.suppress(CrashError):
            rig.review(rig.runners(), CLAUDE_BUILT, store)
        rig.review(rig.runners(), CLAUDE_BUILT, store)
        comments = rig.comments()
        assert len(comments) == 1
        assert "APPROVE" in comments[0]


def test_the_comment_is_length_bounded(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        notes = [rnd(2000) for _ in range(150)]
        runners = rig.runners(codex=approve(rig.ticket, notes=notes))
        rig.review(runners, CLAUDE_BUILT)
        comments = rig.comments()
        assert len(comments) == 1
        assert len(comments[0]) <= LIMIT


def test_the_comment_carries_no_secret_and_no_denylisted_text(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        secret = secret_shape()
        term = forbidden_term()
        notes = [f"Found {secret} in the log.", f"This was copied from {term}."]
        blocking = [{"n": 1, "file": "a.py", "line": 2, "why": f"{secret} {term}"}]
        runners = rig.runners(
            codex=approve(rig.ticket, verdict="CHANGES", notes=notes, blocking=blocking)
        )
        rig.review(runners, CLAUDE_BUILT)
        comments = rig.comments()
        assert len(comments) == 1
        assert secret not in comments[0]
        assert term not in comments[0]
