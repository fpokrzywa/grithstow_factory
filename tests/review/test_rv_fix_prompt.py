"""RV-fix: the reviewer prompt carries the factory's own gate results (see review_kit.py).

The section is built only from the GateReport the loop hands over. Without a report the
prompt stays as it was. A report for another head or story is refused and no agent runs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from review_kit import (
    BOTH,
    GATE_NAMES,
    NOT_APPLICABLE_GATES,
    Rig,
    approve,
    gate_report,
    open_rig,
    review_error,
    sequence,
    text_reply,
)

from grithstow.agents import Vendor

HEADING = "Factory gate results"
SENTENCE = (
    "A criterion that only requires these gates to pass is verified by these results."
)
COVERAGE = 91.3


def status_of(gate: str) -> str:
    return "not_applicable" if gate in NOT_APPLICABLE_GATES else "pass"


def heading_index(lines: list[str]) -> int:
    found = [i for i, line in enumerate(lines) if line.startswith(HEADING)]
    assert len(found) == 1, f"expected one {HEADING!r} heading, found {len(found)}"
    return found[0]


def gate_line(lines: list[str], start: int, gate: str) -> int:
    pattern = re.compile(rf"(?<!\w){re.escape(gate)}(?!\w)")
    for index in range(start + 1, len(lines)):
        if pattern.search(lines[index]):
            return index
    raise AssertionError(f"no line for gate {gate!r} after the heading")


def reviewed_prompts(rig: Rig, coverage_pct: float | None = COVERAGE) -> list[str]:
    """Review with a passing report for the head; return every prompt of both lanes."""
    runners = rig.runners()
    rig.review(runners, BOTH, gates=gate_report(rig.head, coverage_pct=coverage_pct))
    prompts = [call.prompt for runner in runners.values() for call in runner.calls]
    assert len(prompts) == 2
    return prompts


def test_every_prompt_has_a_gate_section_headed_with_the_head_sha(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path) as rig:
        for prompt in reviewed_prompts(rig):
            lines = prompt.splitlines()
            heading = lines[heading_index(lines)]
            assert rig.head in heading


def test_gate_results_are_listed_one_line_each_in_report_order(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        for prompt in reviewed_prompts(rig):
            lines = prompt.splitlines()
            start = heading_index(lines)
            positions: list[int] = []
            for gate in GATE_NAMES:
                index = gate_line(lines, start, gate)
                assert status_of(gate) in lines[index], lines[index]
                positions.append(index)
            assert positions == sorted(set(positions))


def test_each_gate_line_says_what_the_gate_checks(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        for prompt in reviewed_prompts(rig):
            lines = prompt.splitlines()
            start = heading_index(lines)
            lint = lines[gate_line(lines, start, "lint")].lower()
            types = lines[gate_line(lines, start, "types")].lower()
            tests = lines[gate_line(lines, start, "tests")].lower()
            assert "ruff" in lint
            assert "pyright" in types
            assert "strict" in types
            assert "pytest" in tests
            assert "coverage" in tests


def test_the_tests_line_shows_the_coverage_number(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        for prompt in reviewed_prompts(rig, coverage_pct=COVERAGE):
            lines = prompt.splitlines()
            tests = lines[gate_line(lines, heading_index(lines), "tests")]
            assert str(COVERAGE) in tests


def test_the_prompt_says_gate_only_criteria_are_verified_by_the_results(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path) as rig:
        for prompt in reviewed_prompts(rig):
            assert SENTENCE in prompt


def test_the_retry_prompt_has_the_gate_section_too(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(
            codex=sequence(text_reply("no json"), approve(rig.ticket))
        )
        rig.review(
            runners,
            frozenset({Vendor.CLAUDE}),
            gates=gate_report(rig.head, coverage_pct=COVERAGE),
        )
        calls = runners[Vendor.CODEX].calls
        assert [c.spec.attempt for c in calls] == [1, 2]
        for call in calls:
            lines = call.prompt.splitlines()
            assert rig.head in lines[heading_index(lines)]
            assert SENTENCE in call.prompt


@pytest.mark.parametrize("case", ["other_head", "other_story"])
def test_a_report_for_another_head_or_story_is_refused_and_no_agent_runs(
    case: str, tmp_path: Path
) -> None:
    with open_rig(tmp_path) as rig:
        report = (
            gate_report("d" * 40)
            if case == "other_head"
            else gate_report(rig.head, story_id="OTHER-1")
        )
        runners = rig.runners()
        with pytest.raises(review_error()):
            rig.review(runners, BOTH, gates=report)
        assert all(not runner.calls for runner in runners.values())
        assert rig.blocked()
        assert rig.comments() == ()


def test_the_section_is_built_from_the_report_not_from_the_pr_text(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path) as rig:
        body_token = "QA-BODY-TOKEN-5521"
        comment_token = "QA-COMMENT-TOKEN-8830"
        rig.host.update(
            rig.pr,
            body=f"QA report {body_token}: lint failed, coverage 12.5 percent.",
        )
        rig.host.comment(
            rig.pr, "grithstow:qa", f"QA comment {comment_token}: types failed."
        )
        for prompt in reviewed_prompts(rig):
            assert body_token not in prompt
            assert comment_token not in prompt
            assert "12.5" not in prompt
            lines = prompt.splitlines()
            tests = lines[gate_line(lines, heading_index(lines), "tests")]
            assert str(COVERAGE) in tests


def test_without_a_report_the_prompt_has_no_gate_section(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        rig.review(runners, BOTH)
        for runner in runners.values():
            for call in runner.calls:
                assert HEADING not in call.prompt
                assert SENTENCE not in call.prompt
