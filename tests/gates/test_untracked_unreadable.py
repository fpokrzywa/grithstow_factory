"""S0-1 R7: an untracked folder or file that cannot be read is an error.

git only warns about an unreadable untracked folder, leaves its contents out of the
listing and exits 0, so a scan that trusts the listing passes without having seen those
files. The gates must not pass: every gate of the run is ERROR with a checkout.* finding
that names the path (docs/contracts/gate-result.md). The folder is made unreadable with
a share-nothing handle on Windows and chmod 0 elsewhere (run as an ordinary user).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from repo_support import FORBIDDEN_TERMS, GateRun, Repo, gate_result
from s01_support import commit_files, hold_without_sharing

TERM = FORBIDDEN_TERMS[0]


def assert_unreadable_error(result: GateRun, name: str, *gates: str) -> None:
    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False
    for gate in gates:
        item: dict[str, Any] = gate_result(result.report, gate)
        assert item["status"] == "error", f"{gate}: {result.output}"
        assert name in json.dumps(item), f"{gate} does not name {name}"
        rules = [finding["rule"] for finding in item["findings"]]
        assert any(rule.startswith("checkout.") for rule in rules), rules


@pytest.mark.parametrize(
    "layout",
    ["folder", "nested-folder", "folder-with-term"],
)
def test_an_unreadable_untracked_folder_is_an_error(
    layout: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo(f"unreadable-{layout}")
    commit_files(repo, {"clean.py": "value = 1\n"})
    inner = "locked"
    content = f"import {TERM}\n" if layout == "folder-with-term" else "value = 2\n"
    if layout == "nested-folder":
        (repo.path / "pkg" / inner).mkdir(parents=True)
        (repo.path / "pkg" / inner / "x.py").write_text(content, encoding="utf-8")
        target = repo.path / "pkg" / inner
    else:
        (repo.path / inner).mkdir()
        (repo.path / inner / "x.py").write_text(content, encoding="utf-8")
        target = repo.path / inner
    release = hold_without_sharing(target)
    try:
        result = run_gates(repo.path, only=["forbidden_source", "licenses"])
    finally:
        release()

    assert_unreadable_error(result, inner, "forbidden_source", "licenses")


def test_an_unreadable_untracked_file_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Control: this already worked for files; the fix must keep it.
    repo = new_repo("unreadable-untracked-file")
    commit_files(repo, {"clean.py": "value = 1\n"})
    target = repo.path / "scratch.py"
    target.write_text("value = 2\n", encoding="utf-8")
    release = hold_without_sharing(target)
    try:
        result = run_gates(repo.path, only=["forbidden_source"])
    finally:
        release()

    assert_unreadable_error(result, "scratch.py", "forbidden_source")


def test_a_readable_untracked_folder_is_scanned_and_an_empty_one_is_fine(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Control: readable untracked content is still read, and an empty folder is no error.
    repo = new_repo("readable-untracked")
    commit_files(repo, {"clean.py": "value = 1\n"})
    (repo.path / "empty").mkdir()
    (repo.path / "open").mkdir()
    (repo.path / "open" / "x.py").write_text(f"import {TERM}\n", encoding="utf-8")

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    item = gate_result(result.report, "forbidden_source")
    assert item["status"] == "fail", result.output
    paths = {finding["path"] for finding in item["findings"]}
    assert paths == {"open/x.py"}, paths


def test_empty_and_clean_untracked_folders_pass(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("clean-untracked")
    commit_files(repo, {"clean.py": "value = 1\n"})
    (repo.path / "empty").mkdir()
    (repo.path / "notes").mkdir()
    (repo.path / "notes" / "a.txt").write_text("plain words\n", encoding="utf-8")

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "forbidden_source")["status"] == "pass"
