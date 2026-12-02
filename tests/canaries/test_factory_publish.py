"""S0-8: the report of a factory story has boundary not_applicable, and is still published.

The boundary gate does not apply to the factory repository (docs/contracts/gate-result.md:
`passed` is true for every gate PASS or an allowed NOT_APPLICABLE). StoryPrOpener must
therefore publish a complete local report whose boundary is not_applicable, for the
factory only. It must still refuse not_applicable for any other gate, and for a product
repository (the product profile never says boundary does not apply).

The reports are built by hand (no gate runs): this is about what the opener accepts.
Assumptions: K1 and K2 in canary_support.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from canary_support import (
    BASE_BRANCH,
    BRANCH,
    STORY,
    Scratch,
    commit_on_branch,
    make_scratch,
    make_ticket,
    refs,
)

from grithstow.gates.models import GateName, GateReport, GateResult, GateStatus
from grithstow.prs import PrError
from grithstow.worktrees.config import gate_project_name

FACTORY = "grithstow_factory"
FACTORY_REPORT = "fpokrzywa/grithstow_factory"
LOCAL: tuple[GateName, ...] = (
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
)


def report_for(
    scratch: Scratch, project: str, *, not_applicable: GateName | None
) -> GateReport:
    results: list[GateResult] = []
    for gate in LOCAL:
        status = (
            GateStatus.NOT_APPLICABLE if gate == not_applicable else GateStatus.PASS
        )
        results.append(
            GateResult(
                gate=gate,
                status=status,
                tool="fixture",
                tool_version="1",
                seconds=0.1,
                detail="the profile says this gate does not apply"
                if status is GateStatus.NOT_APPLICABLE
                else "",
            )
        )
    return GateReport(
        schema_version=1,
        project=project,
        story_id=STORY,
        base_sha=scratch.base_sha,
        head_sha=scratch.head(),
        ran_at="2026-11-25T10:00:00Z",
        stage="local",
        results=tuple(results),
        coverage_pct=100.0,
        passed=True,
        blocked_reasons=(),
    )


def prepared(tmp_path: Path, project: str) -> Scratch:
    scratch = make_scratch(tmp_path, project)
    commit_on_branch(scratch, {"src/feature.py": "VALUE = 2\n"}, "S0-8: change")
    return scratch


def test_a_factory_report_with_boundary_not_applicable_is_published(
    tmp_path: Path,
) -> None:
    scratch = prepared(tmp_path, FACTORY)
    report = report_for(scratch, FACTORY_REPORT, not_applicable="boundary")

    pr = scratch.opener.publish(make_ticket(), scratch.wt, report)

    assert pr.draft is True
    assert pr.head_sha == scratch.head()
    assert refs(scratch.remote) == {f"refs/heads/{BRANCH}": scratch.head()}
    assert scratch.base_sha != scratch.head()
    assert pr.base_branch == BASE_BRANCH


def test_not_applicable_for_any_other_gate_is_refused_and_nothing_is_pushed(
    tmp_path: Path,
) -> None:
    scratch = prepared(tmp_path, FACTORY)
    report = report_for(scratch, FACTORY_REPORT, not_applicable="lint")

    with pytest.raises(PrError):
        scratch.opener.publish(make_ticket(), scratch.wt, report)

    assert refs(scratch.remote) == {}
    assert scratch.spy.pushes == 0
    assert scratch.host.find(BRANCH) is None


def test_a_product_repository_never_gets_boundary_not_applicable(
    tmp_path: Path,
) -> None:
    scratch = prepared(tmp_path, "linnake")
    report = report_for(
        scratch, gate_project_name(scratch.wt.project), not_applicable="boundary"
    )

    with pytest.raises(PrError) as refusal:
        scratch.opener.publish(make_ticket(), scratch.wt, report)
    assert str(refusal.value) == "Publishing requires passing local gates."

    assert refs(scratch.remote) == {}
    assert scratch.spy.pushes == 0
    assert scratch.host.find(BRANCH) is None
