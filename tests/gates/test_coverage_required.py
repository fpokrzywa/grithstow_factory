"""S0-1 R11: when the tests gate runs, a coverage report is required.

A missing, empty or malformed coverage report is an error; coverage_pct is null only
when the tests gate did not run. The fake python serves canned pytest output and writes
(or does not write) the coverage file the gate asks for with --cov-report=json:.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import NOQA_E402, GateRun, Repo, gate_result
from s01_support import (
    FakeTools,
    commit_files,
    coverage_json,
    make_fake_tools,
    pyright_report,
)

# name -> what the fake pytest leaves at the coverage path (None: no file at all)
BROKEN: dict[str, str | None] = {
    "missing": None,
    "empty": "",
    "not-json": "{not json",
    "json-list": "[]",
    "no-totals": json.dumps({"files": {}}),
    "no-percent": json.dumps({"totals": {"num_statements": 3}}),
    "percent-text": json.dumps({"totals": {"percent_covered": "83.5"}}),
    "percent-bool": json.dumps({"totals": {"percent_covered": True}}),
}


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def run_tests_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    name: str,
    coverage: str | None,
    *,
    exit_code: int = 0,
    stdout: str = "1 passed\n",
) -> GateRun:
    repo = new_repo(f"coverage-{name}")
    commit_files(
        repo,
        {
            "src/app.py": "VALUE = 1\n",
            "tests/test_ok.py": "def test_ok() -> None:\n    assert True\n",
        },
    )
    fake_tools.set_spec("pytest", "--version", stdout="pytest 9.2.0\n")
    fake_tools.set_spec(
        "pytest", "run", exit_code=exit_code, stdout=stdout, coverage=coverage
    )
    return run_gates(repo.path, only=["tests"], extra_env=fake_tools.env())


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_a_missing_or_malformed_coverage_report_is_an_error(
    name: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    result = run_tests_gate(new_repo, run_gates, fake_tools, name, BROKEN[name])

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] == "error", result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False


@pytest.mark.parametrize("percent", [83.5, 0, 100, 42], ids=str)
def test_a_complete_coverage_report_passes_and_is_reported(
    percent: float | int,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    result = run_tests_gate(
        new_repo,
        run_gates,
        fake_tools,
        f"valid-{percent}",
        coverage_json(percent),
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] == "pass", result.output
    assert result.report["coverage_pct"] == float(percent), result.report
    assert f"{float(percent):.2f}" in gate_result(result.report, "tests")["detail"]


def test_failing_tests_with_a_complete_coverage_report_fail(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    # Control: coverage does not turn a red run green, and is still reported.
    result = run_tests_gate(
        new_repo,
        run_gates,
        fake_tools,
        "failing",
        coverage_json(64.25),
        exit_code=1,
        stdout="FAILED tests/test_ok.py::test_ok\n1 failed in 0.1s\n",
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] == "fail", result.output
    assert result.report["coverage_pct"] == 64.25, result.report


def test_coverage_is_null_when_the_tests_gate_did_not_run(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("coverage-not-run")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec("ruff", "check", stdout="[]")
    fake_tools.set_spec("ruff", "format", stdout="")
    fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    fake_tools.set_spec("pyright", "run", stdout=pyright_report())

    result = run_gates(repo.path, only=["lint", "types"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert result.report["coverage_pct"] is None
    assert gate_result(result.report, "lint")["status"] == "pass", result.output


REAL_TEST = """import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import app  @E402@


def test_value() -> None:
    assert app.VALUE == 1
""".replace("@E402@", NOQA_E402)


def test_a_real_pytest_run_reports_numeric_coverage(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Control with the real pytest and pytest-cov: the report the gate asks for exists.
    repo = new_repo("coverage-real")
    commit_files(repo, {"src/app.py": "VALUE = 1\n", "tests/test_value.py": REAL_TEST})

    result = run_gates(repo.path, only=["tests"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] == "pass", result.output
    percent = result.report["coverage_pct"]
    assert isinstance(percent, float) and 0.0 <= percent <= 100.0, percent
