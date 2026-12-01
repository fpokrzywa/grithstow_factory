"""S0-1 B9: a tool's exit code must agree with what it printed.

ruff exiting 1 with no parsed findings, and pyright printing a JSON object without a
diagnostics field or exiting 1 with no diagnostics, are errors. They are never a pass.
Clean and finding runs stay as they are. The fake python serves canned output for
`-m ruff` and `-m pyright` (see s01_support).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import GateRun, Repo, gate_findings, gate_result
from s01_support import FakeTools, commit_files, make_fake_tools, pyright_report


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def base_repo(new_repo: Callable[[str], Repo], name: str) -> Repo:
    repo = new_repo(name)
    commit_files(
        repo,
        {
            "src/app.py": "VALUE = 1\n",
            "tests/test_app.py": "def test_app() -> None:\n    assert True\n",
        },
    )
    return repo


def set_ruff(
    fake_tools: FakeTools,
    *,
    check_exit: int,
    check_stdout: str,
) -> None:
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec("ruff", "check", exit_code=check_exit, stdout=check_stdout)
    fake_tools.set_spec("ruff", "format", exit_code=0, stdout="")


def set_pyright(fake_tools: FakeTools, *, exit_code: int, stdout: str) -> None:
    fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    fake_tools.set_spec("pyright", "run", exit_code=exit_code, stdout=stdout)


def test_ruff_exit_one_without_findings_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "ruff-empty-failure")
    set_ruff(fake_tools, check_exit=1, check_stdout="[]")

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "lint")["status"] == "error", result.output


def test_ruff_clean_run_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "ruff-clean")
    set_ruff(fake_tools, check_exit=0, check_stdout="[]")

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "lint")["status"] == "pass", result.output


def test_ruff_finding_fails_with_the_ruff_code(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "ruff-finding")
    finding = {
        "code": "F401",
        "filename": str(repo.path / "src" / "app.py"),
        "location": {"row": 1, "column": 1},
        "message": "unused import",
    }
    set_ruff(fake_tools, check_exit=1, check_stdout=json.dumps([finding]))

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "lint")["status"] == "fail", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "lint")]
    assert "lint.F401" in rules, rules


def test_pyright_output_without_a_diagnostics_field_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "pyright-no-field")
    set_pyright(fake_tools, exit_code=0, stdout='{"version": "1.1.400"}')

    result = run_gates(repo.path, only=["types"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "error", result.output


def test_pyright_exit_one_without_diagnostics_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "pyright-empty-failure")
    set_pyright(fake_tools, exit_code=1, stdout='{"generalDiagnostics": []}')

    result = run_gates(repo.path, only=["types"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "error", result.output


def test_pyright_clean_run_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "pyright-clean")
    # Changed for S0-1 R6: a clean report carries a summary (the old fixture had none).
    set_pyright(fake_tools, exit_code=0, stdout=pyright_report())

    result = run_gates(repo.path, only=["types"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "pass", result.output


def test_pyright_error_diagnostic_fails_with_the_pyright_rule(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = base_repo(new_repo, "pyright-finding")
    diagnostic = {
        "file": str(repo.path / "src" / "app.py"),
        "severity": "error",
        "message": "Attribute is unknown",
        "rule": "reportAttributeAccessIssue",
        "range": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 0, "character": 1},
        },
    }
    # Changed for S0-1 R6: the report carries a summary that agrees with the diagnostics.
    payload = pyright_report([diagnostic], errors=1)
    set_pyright(fake_tools, exit_code=1, stdout=payload)

    result = run_gates(repo.path, only=["types"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "types")["status"] == "fail", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "types")]
    assert "types.reportAttributeAccessIssue" in rules, rules
