"""S0-1 R6: a pyright report counts only with a complete, consistent summary.

The report must have a summary with an integer errorCount and a filesAnalyzed of at
least 1, consistent with the diagnostics and with the exit code. A report without a
summary, or exit 0 with an empty diagnostics array and no evidence that a file was
analyzed, is never a pass. The fake python serves the canned pyright output.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from repo_support import GateRun, Repo, gate_findings, gate_result
from s01_support import FakeTools, commit_files, make_fake_tools, pyright_report


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def diagnostic(severity: str = "error") -> dict[str, Any]:
    return {
        "file": "src/app.py",
        "severity": severity,
        "message": "Attribute is unknown",
        "rule": "reportAttributeAccessIssue",
        "range": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 0, "character": 1},
        },
    }


def raw(diagnostics: list[dict[str, Any]], **summary: Any) -> str:
    return json.dumps({"generalDiagnostics": diagnostics, "summary": summary})


# Reports the gate must refuse: each is ERROR with the given exit code.
INCOMPLETE: dict[str, tuple[int, str]] = {
    "no-summary-key": (0, json.dumps({"generalDiagnostics": []})),
    "summary-null": (0, json.dumps({"generalDiagnostics": [], "summary": None})),
    "summary-empty": (0, raw([])),
    "no-error-count": (0, raw([], filesAnalyzed=3)),
    "no-files-analyzed": (0, raw([], errorCount=0)),
    "zero-files-analyzed": (0, raw([], errorCount=0, filesAnalyzed=0)),
    "text-error-count": (0, raw([], errorCount="0", filesAnalyzed=3)),
    "bool-error-count": (0, raw([], errorCount=False, filesAnalyzed=3)),
    "float-files-analyzed": (0, raw([], errorCount=0, filesAnalyzed=3.0)),
    # the count says one error, the diagnostics say none (and the reverse)
    "count-above-diagnostics": (0, raw([], errorCount=1, filesAnalyzed=3)),
    "count-below-diagnostics": (
        1,
        raw([diagnostic()], errorCount=0, filesAnalyzed=3),
    ),
    # the exit code disagrees with the findings
    "exit-zero-with-errors": (0, raw([diagnostic()], errorCount=1, filesAnalyzed=3)),
    "exit-one-without-errors": (1, raw([], errorCount=0, filesAnalyzed=3)),
}


def run_types(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    name: str,
    exit_code: int,
    stdout: str,
) -> GateRun:
    repo = new_repo(f"pyright-{name}")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})
    fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    fake_tools.set_spec("pyright", "run", exit_code=exit_code, stdout=stdout)
    return run_gates(repo.path, only=["types"], extra_env=fake_tools.env())


@pytest.mark.parametrize("name", sorted(INCOMPLETE))
def test_an_incomplete_or_inconsistent_pyright_report_is_an_error(
    name: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    exit_code, stdout = INCOMPLETE[name]

    result = run_types(new_repo, run_gates, fake_tools, name, exit_code, stdout)

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "error", result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False


def test_a_clean_report_with_a_summary_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    result = run_types(
        new_repo, run_gates, fake_tools, "clean", 0, pyright_report(files=7)
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "pass", result.output
    assert gate_findings(result.report, "types") == []


def test_warnings_are_not_errors_when_the_summary_agrees(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    payload = pyright_report([diagnostic("warning")], errors=0, files=2)

    result = run_types(new_repo, run_gates, fake_tools, "warning", 0, payload)

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "pass", result.output


def test_errors_with_a_matching_summary_and_exit_one_fail(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    payload = pyright_report([diagnostic(), diagnostic()], errors=2, files=4)

    result = run_types(new_repo, run_gates, fake_tools, "errors", 1, payload)

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "fail", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "types")]
    assert rules == ["types.reportAttributeAccessIssue"] * 2, rules
