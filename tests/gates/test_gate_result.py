"""S0-1: the JSON written by tools/gates/run_all.sh matches docs/contracts/gate-result.md."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from repo_support import (
    FORBIDDEN_TERMS,
    GATE_NAMES,
    GATE_STATUSES,
    RUN_ALL,
    GateRun,
    Repo,
    run_bash,
    scrubbed_env,
)

REPORT_KEYS = {
    "schema_version",
    "project",
    "story_id",
    "base_sha",
    "head_sha",
    "ran_at",
    "stage",
    "results",
    "coverage_pct",
    "passed",
    "blocked_reasons",
}
RESULT_KEYS = {
    "gate",
    "status",
    "tool",
    "tool_version",
    "seconds",
    "findings",
    "detail",
}
FINDING_KEYS = {"rule", "path", "line", "message"}
PASSING = {"pass", "not_applicable"}


def check_result_shape(item: dict[str, Any]) -> None:
    assert set(item) == RESULT_KEYS, sorted(item)
    assert item["gate"] in GATE_NAMES
    assert item["status"] in GATE_STATUSES
    assert isinstance(item["tool"], str)
    assert isinstance(item["tool_version"], str)
    assert isinstance(item["seconds"], (int, float)) and item["seconds"] >= 0
    assert isinstance(item["detail"], str)
    assert isinstance(item["findings"], list)
    findings = cast(list[dict[str, Any]], item["findings"])
    for finding in findings:
        assert set(finding) == FINDING_KEYS, sorted(finding)
        assert isinstance(finding["rule"], str) and finding["rule"]
        assert finding["path"] is None or isinstance(finding["path"], str)
        assert finding["line"] is None or isinstance(finding["line"], int)
        assert isinstance(finding["message"], str)


def test_json_report_matches_gate_result_contract(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("json-shape")
    repo.write("module_import.py", f"import {FORBIDDEN_TERMS[0]}\n")
    head = repo.commit()

    result = run_gates(repo.path, only=["forbidden_source", "licenses"])

    report = result.report
    assert report is not None, result.output
    assert set(report) == REPORT_KEYS, sorted(report)
    assert isinstance(report["schema_version"], int)
    assert not isinstance(report["schema_version"], bool)
    for key in ("project", "story_id", "base_sha", "head_sha", "ran_at"):
        assert isinstance(report[key], str), key
    assert report["head_sha"] == head
    assert report["stage"] == "local"
    stamp = datetime.fromisoformat(report["ran_at"])
    assert stamp.tzinfo is not None, "ran_at needs a UTC offset"
    assert report["coverage_pct"] is None or isinstance(
        report["coverage_pct"], (int, float)
    )
    assert isinstance(report["passed"], bool)
    assert all(isinstance(reason, str) for reason in report["blocked_reasons"])

    results: list[dict[str, Any]] = report["results"]
    assert isinstance(results, list)
    names = [item["gate"] for item in results]
    assert sorted(names) == ["forbidden_source", "licenses"], (
        "one result per requested gate"
    )
    for item in results:
        check_result_shape(item)

    red = [item for item in results if item["status"] not in PASSING]
    assert report["passed"] is (not red)
    assert len(report["blocked_reasons"]) == len(red), "one blocked line per red gate"
    assert (result.returncode == 0) is report["passed"]
    assert red, "a term in the tree must turn the forbidden-source gate red"
    assert any(
        f["rule"] == "forbidden_source.word" for item in red for f in item["findings"]
    )


def test_default_report_location_is_state_dir_by_head_sha(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
) -> None:
    # Changed for S0-1 B12: a --only run writes <head>.partial.json and never passes.
    repo = new_repo("default-location")
    repo.write("clean.py", "value = 1\n")
    head = repo.commit()
    state = tmp_path / "state"
    env = scrubbed_env(
        {"GRITHSTOW_STATE": str(state), "GRITHSTOW_PYTHON": sys.executable}
    )

    proc = run_bash(RUN_ALL, [str(repo.path), "--only", "forbidden_source"], env=env)

    expected = state / "gates" / f"{head}.partial.json"
    assert expected.is_file(), f"no report at {expected}\n{proc.stdout}{proc.stderr}"
    assert not (state / "gates" / f"{head}.json").exists()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(expected.read_text(encoding="utf-8"))
    assert report["head_sha"] == head
    assert report["passed"] is False
