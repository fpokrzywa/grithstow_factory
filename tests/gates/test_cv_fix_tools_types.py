"""CV-fix A: the types gate reads pyright's report strictly, and says why it refuses one.

The gate runs in process (grithstow.gates.tools.run_types) over a small committed tree.
pyright is replaced where the gate starts it (tools.run_command), so each test chooses
what it prints and how it exits. Only errors count; a report that is incomplete, odd in
shape or at odds with its own summary is ERROR with a fixed detail.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from repo_support import REPO_ROOT, Repo, git
from s01_support import commit_files, pyright_report

import grithstow.gates.tools as tools
from grithstow.gates.checkout import Git, Snapshot, Workspace, take_snapshot
from grithstow.gates.environment import Host, ToolRun
from grithstow.gates.models import GateResult, GateStatus

Reply = ToolRun | Exception | None
START = {"start": {"line": 4, "character": 0}, "end": {"line": 4, "character": 3}}


@dataclass(frozen=True, slots=True)
class Tree:
    path: Path
    snapshot: Snapshot


def make_tree(
    factory: pytest.TempPathFactory, name: str, files: Mapping[str, str]
) -> Tree:
    path = factory.mktemp(name)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    commit_files(Repo(path), files)
    work = factory.mktemp(f"{name}-snapshot")
    host = Host(path, work, REPO_ROOT)
    runner = Git(host)
    return Tree(path, take_snapshot(runner, path, runner.commit(path, "HEAD"), work))


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Tree:
    return make_tree(tmp_path_factory, "cv-types", {"src/app.py": "VALUE = 1\n"})


@pytest.fixture(scope="module")
def notes_only(tmp_path_factory: pytest.TempPathFactory) -> Tree:
    return make_tree(tmp_path_factory, "cv-notes", {"notes.txt": "nothing to check\n"})


GREEN: dict[str, Reply] = {
    "version": ToolRun(0, "pyright 1.1.400\n", ""),
    "run": ToolRun(0, pyright_report(), ""),
}


def types(
    tree: Tree,
    patch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    factory: Path = REPO_ROOT,
    **replies: Reply,
) -> GateResult:
    """Run the gate with pyright answering as `replies` say (green for the others)."""
    answers = {**GREEN, **replies}

    def run(
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float = 600,
    ) -> ToolRun | None:
        reply = answers["version" if "--version" in argv else "run"]
        if isinstance(reply, Exception):
            raise reply
        return reply

    patch.setattr(tools, "run_command", run)
    host = Host(tree.path, tmp_path / "work", REPO_ROOT)
    work = Workspace(host, Git(host), tree.snapshot, "", tmp_path / "work")
    return tools.run_types(work, factory)


def diagnostic(
    severity: str = "error",
    rule: str | None = "reportAttributeAccessIssue",
    file: str = "src/app.py",
    where: object = START,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "file": file,
        "severity": severity,
        "message": "a message",
        "range": where,
    }
    if rule is not None:
        item["rule"] = rule
    return item


def printed(report: object, code: int = 1) -> ToolRun:
    return ToolRun(code, json.dumps(report), "")


def test_a_green_run_passes(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = types(tree, monkeypatch, tmp_path)

    assert result.status is GateStatus.PASS
    assert result.tool == "pyright"
    assert result.tool_version == "1.1.400"


@pytest.mark.parametrize(
    "reply",
    [ToolRun(0, "nothing\n", ""), ToolRun(1, "pyright 1.1.400\n", ""), None],
    ids=["no-version-number", "version-call-fails", "does-not-start"],
)
def test_pyright_that_gives_no_version_is_a_missing_tool(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: Reply
) -> None:
    result = types(tree, monkeypatch, tmp_path, version=reply)

    assert result.status is GateStatus.ERROR
    assert result.detail == "pyright is not installed: tool missing"


def test_a_tree_with_neither_src_nor_tests_has_nothing_to_check(
    notes_only: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = types(notes_only, monkeypatch, tmp_path)

    assert result.status is GateStatus.ERROR
    assert result.detail == "nothing to check: no src or tests folder"
    assert result.tool_version == "1.1.400"


def test_a_factory_without_pyright_settings_is_an_error(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = types(tree, monkeypatch, tmp_path, factory=tmp_path / "no-factory")

    assert result.status is GateStatus.ERROR
    assert result.detail == "the factory has no readable [tool.pyright] settings"


@pytest.mark.parametrize(
    "text",
    ["[tool.pyright\n", "[project]\nname = 'x'\n", "[tool]\npyright = 5\n", "\xff"],
    ids=["bad-toml", "no-tool-table", "pyright-not-a-table", "not-utf8"],
)
def test_a_factory_whose_pyproject_has_no_usable_pyright_table_is_an_error(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    factory = tmp_path / "factory"
    factory.mkdir()
    (factory / "pyproject.toml").write_bytes(text.encode("latin-1"))

    result = types(tree, monkeypatch, tmp_path, factory=factory)

    assert result.status is GateStatus.ERROR
    assert result.detail == "the factory has no readable [tool.pyright] settings"


def test_the_config_for_the_run_is_gone_when_the_run_is_over(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    types(tree, monkeypatch, tmp_path)

    assert not list((tmp_path / "work").rglob("pyrightconfig.json"))


@pytest.mark.parametrize(
    ("reply", "detail"),
    [
        (ToolRun(2, pyright_report(), ""), "pyright exited 2"),
        (ToolRun(-1, "", ""), "pyright exited -1"),
        (None, "pyright did not run or timed out"),
    ],
    ids=["exit-two", "exit-minus-one", "does-not-start"],
)
def test_a_pyright_run_that_is_neither_a_pass_nor_a_fail_is_an_error(
    tree: Tree,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reply: Reply,
    detail: str,
) -> None:
    result = types(tree, monkeypatch, tmp_path, run=reply)

    assert result.status is GateStatus.ERROR
    assert result.detail == detail


def test_an_error_with_its_range_is_a_finding_at_the_next_line(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = pyright_report([diagnostic()], errors=1, files=2)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(1, report, ""))

    assert result.status is GateStatus.FAIL
    assert [(f.rule, f.path, f.line) for f in result.findings] == [
        ("types.reportAttributeAccessIssue", "src/app.py", 5)
    ]
    assert result.findings[0].message == "pyright reports this rule here"


def test_an_error_without_a_range_is_a_finding_without_a_line(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    item = diagnostic()
    del item["range"]
    report = pyright_report([item], errors=1, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(1, report, ""))

    assert [(f.path, f.line) for f in result.findings] == [("src/app.py", None)]


def test_a_rule_pyright_does_not_have_and_a_missing_rule_become_the_error_rule(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    items = [diagnostic(rule="not-a-pyright-rule"), diagnostic(rule=None)]
    report = pyright_report(items, errors=2, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(1, report, ""))

    assert [f.rule for f in result.findings] == ["types.error", "types.error"]


def test_a_file_the_commit_does_not_have_loses_its_path(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = pyright_report([diagnostic(file="ghost.py")], errors=1, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(1, report, ""))

    assert [f.path for f in result.findings] == [None]


@pytest.mark.parametrize("severity", ["warning", "information"])
def test_warnings_and_information_do_not_count(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, severity: str
) -> None:
    report = pyright_report([diagnostic(severity)], errors=0, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(0, report, ""))

    assert result.status is GateStatus.PASS
    assert result.findings == ()


def test_warnings_do_not_hide_the_errors_after_them(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    items = [diagnostic("warning"), diagnostic("error", "reportCallIssue")]
    report = pyright_report(items, errors=1, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(1, report, ""))

    assert [f.rule for f in result.findings] == ["types.reportCallIssue"]


@pytest.mark.parametrize(
    "report",
    [
        {"summary": {"errorCount": 0, "filesAnalyzed": 1}},
        {"generalDiagnostics": "none", "summary": {}},
        {"generalDiagnostics": [3], "summary": {}},
        {"generalDiagnostics": [diagnostic("fatal")], "summary": {}},
        {"generalDiagnostics": [{**diagnostic(), "severity": None}], "summary": {}},
        {"generalDiagnostics": [{**diagnostic(), "severity": ""}], "summary": {}},
        {"generalDiagnostics": [{**diagnostic(), "file": ""}], "summary": {}},
        {"generalDiagnostics": [diagnostic(where="here")], "summary": {}},
        {"generalDiagnostics": [diagnostic(where={"start": 1})], "summary": {}},
        {
            "generalDiagnostics": [diagnostic(where={"start": {"line": "1"}})],
            "summary": {},
        },
        {"generalDiagnostics": [], "summary": [1]},
    ],
    ids=[
        "no-diagnostics",
        "diagnostics-not-a-list",
        "diagnostic-not-an-object",
        "unknown-severity",
        "severity-null",
        "severity-empty",
        "file-empty",
        "range-not-an-object",
        "start-not-an-object",
        "line-not-a-number",
        "summary-not-an-object",
    ],
)
def test_a_report_of_the_wrong_shape_is_unreadable(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, report: object
) -> None:
    result = types(tree, monkeypatch, tmp_path, run=printed(report))

    assert result.status is GateStatus.ERROR
    assert result.detail == "pyright printed an unreadable report"
    assert result.tool_version == "1.1.400"


@pytest.mark.parametrize("text", ["", "not json", "[1, 2]", "[" * 100000])
def test_output_that_is_not_a_json_object_is_unreadable(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    result = types(tree, monkeypatch, tmp_path, run=ToolRun(0, text, ""))

    assert result.status is GateStatus.ERROR
    assert result.detail == "pyright printed an unreadable report"


def test_a_count_that_differs_from_the_errors_listed_is_an_error(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = pyright_report([diagnostic()], errors=2, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(1, report, ""))

    assert result.status is GateStatus.ERROR
    assert result.detail == "pyright's count disagrees"
    assert len(result.findings) == 1


def test_a_run_that_analyzed_no_file_is_an_error(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = pyright_report([], errors=0, files=0)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(0, report, ""))

    assert result.status is GateStatus.ERROR
    assert result.detail == "pyright analyzed no file"


@pytest.mark.parametrize(
    ("code", "errors", "detail"),
    [
        (1, 0, "pyright exited 1 with 0 findings: they disagree"),
        (0, 1, "pyright exited 0 with 1 findings: they disagree"),
    ],
)
def test_an_exit_code_that_disagrees_with_the_findings_is_an_error(
    tree: Tree,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    code: int,
    errors: int,
    detail: str,
) -> None:
    items = [diagnostic()] * errors
    report = pyright_report(items, errors=errors, files=1)

    result = types(tree, monkeypatch, tmp_path, run=ToolRun(code, report, ""))

    assert result.status is GateStatus.ERROR
    assert result.detail == detail


def test_a_crash_inside_the_gate_is_an_error_not_a_pass(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = types(tree, monkeypatch, tmp_path, run=ValueError("{secret}"))

    assert result.status is GateStatus.ERROR
    assert result.tool == "grithstow"
    assert result.detail == "crashed (ValueError)"
