"""S0-9: which vendor reviews, and when there is no review at all (see review_kit.py)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from review_kit import (
    BOTH,
    OTHER,
    FakeRunner,
    approve,
    changes,
    marker,
    open_rig,
    review_error,
)

from grithstow.agents import AgentRunner, Vendor


@pytest.mark.parametrize("builder", [Vendor.CLAUDE, Vendor.CODEX])
def test_the_other_vendor_posts_the_one_verdict(
    tmp_path: Path, builder: Vendor
) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        verdicts = rig.review(runners, frozenset({builder}))
        reviewer = OTHER[builder]
        assert [v.reviewer for v in verdicts] == [reviewer.value]
        assert [v.verdict for v in verdicts] == ["APPROVE"]
        assert len(runners[reviewer].calls) == 1
        assert runners[builder].calls == []
        comments = rig.comments()
        assert len(comments) == 1
        assert reviewer.value in marker(comments[0])


def test_both_vendors_review_when_both_built(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        verdicts = rig.review(runners, BOTH)
        assert {v.reviewer for v in verdicts} == {"claude", "codex"}
        assert len(verdicts) == 2
        assert all(len(runner.calls) == 1 for runner in runners.values())
        comments = rig.comments()
        assert len(comments) == 2
        assert len({marker(c) for c in comments}) == 2


def test_with_two_builders_one_changes_verdict_is_not_an_approval(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(claude=changes(rig.ticket))
        verdicts = rig.review(runners, BOTH)
        by_vendor = {v.reviewer: v.verdict for v in verdicts}
        assert by_vendor == {"claude": "CHANGES", "codex": "APPROVE"}
        assert len(rig.comments()) == 2


@pytest.mark.parametrize("built_by", [frozenset[str](), frozenset({"gemini"})])
def test_unknown_or_empty_built_by_is_blocked_without_any_run(
    tmp_path: Path, built_by: frozenset[str]
) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        with pytest.raises(review_error()):
            rig.review(runners, cast("frozenset[Vendor]", built_by))
        assert all(runner.calls == [] for runner in runners.values())
        assert rig.comments() == ()
        assert rig.blocked()


@pytest.mark.parametrize("builder", [Vendor.CLAUDE, Vendor.CODEX])
def test_no_lane_for_the_other_vendor_is_blocked_never_same_vendor(
    tmp_path: Path, builder: Vendor
) -> None:
    with open_rig(tmp_path) as rig:
        same = FakeRunner(approve(rig.ticket))
        lanes: dict[Vendor, AgentRunner] = {builder: same}
        with pytest.raises(review_error()):
            rig.review(lanes, frozenset({builder}))
        assert same.calls == []
        assert rig.comments() == ()
        assert rig.blocked()


def test_both_built_but_one_lane_missing_is_blocked(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        lanes: dict[Vendor, AgentRunner] = {Vendor.CODEX: runners[Vendor.CODEX]}
        with pytest.raises(review_error()):
            rig.review(lanes, BOTH)
        assert rig.blocked()
        assert not any("APPROVE" in c for c in rig.comments())
