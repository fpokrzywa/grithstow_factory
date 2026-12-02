"""S0-1 B5 and B6: gitleaks reports, and which paths the scans may skip.

B5: each scan must leave a valid, complete report. A missing, empty or malformed report,
or an exit code that disagrees with the findings, is an error. The fake gitleaks is the
tool here (GRITHSTOW_GITLEAKS); its canned modes cover each case.

B6: local-state exclusions apply only to untracked files. Committed paths, history
included, are never excluded. The fake applies the allowlist paths of the --config it is
given to every file, as gitleaks does, so the config decides what is skipped.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import GateRun, Repo, gate_findings, gate_result
from s01_support import FAKE_MARKER, FakeTools, commit_files, make_fake_tools


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def secrets_run(
    run_gates: Callable[..., GateRun],
    repo: Repo,
    fake_tools: FakeTools,
    mode: str,
) -> GateRun:
    fake_tools.set_gitleaks_mode(mode)
    return run_gates(repo.path, only=["secrets"], extra_env=fake_tools.env())


@pytest.mark.parametrize("mode", ["clean-no-report", "finding-no-report"])
def test_scan_without_a_report_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    mode: str,
) -> None:
    repo = new_repo(f"no-report-{mode}")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})

    result = secrets_run(run_gates, repo, fake_tools, mode)

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "error", result.output
    assert result.report["passed"] is False


@pytest.mark.parametrize("mode", ["clean-empty-report", "finding-empty-report"])
def test_empty_report_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    mode: str,
) -> None:
    repo = new_repo(f"empty-report-{mode}")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})

    result = secrets_run(run_gates, repo, fake_tools, mode)

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "error", result.output
    assert result.report["passed"] is False


def test_malformed_report_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("malformed-report")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})

    result = secrets_run(run_gates, repo, fake_tools, "malformed")

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "error", result.output


def test_clean_complete_reports_pass(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("clean-report")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})

    result = secrets_run(run_gates, repo, fake_tools, "clean")

    assert result.returncode == 0, result.output
    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "pass", result.output


def test_finding_report_fails_with_the_gitleaks_rule(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("finding-report")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})

    result = secrets_run(run_gates, repo, fake_tools, "finding")

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "fail", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "secrets")]
    assert "secret.github-pat" in rules, rules


def test_gitleaks_exit_two_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("tool-error")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})

    result = secrets_run(run_gates, repo, fake_tools, "tool-error")

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "error", result.output


def test_marker_in_a_tracked_file_outside_local_state_is_reported(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("tracked-plain")
    commit_files(repo, {"src/planted.py": f"NOTE = '{FAKE_MARKER}'\n"})

    result = secrets_run(run_gates, repo, fake_tools, "scan")

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "fail", result.output


def test_tracked_file_under_a_local_state_folder_is_scanned(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("tracked-venv")
    commit_files(
        repo,
        {".venv/planted.txt": f"{FAKE_MARKER}\n", "src/app.py": "VALUE = 1\n"},
    )

    result = secrets_run(run_gates, repo, fake_tools, "scan")

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "fail", result.output
    paths = [item["path"] for item in gate_findings(result.report, "secrets")]
    assert ".venv/planted.txt" in paths, paths


def test_untracked_local_state_is_not_reported(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("untracked-venv")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})
    local = repo.path / ".venv"
    local.mkdir()
    (local / "planted.txt").write_text(f"{FAKE_MARKER}\n", encoding="utf-8")

    result = secrets_run(run_gates, repo, fake_tools, "scan")

    assert result.report is not None, result.output
    assert gate_result(result.report, "secrets")["status"] == "pass", result.output
