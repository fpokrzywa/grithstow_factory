"""CV-fix A: the tests gate refuses a pytest run it cannot account for, and says why.

The gate runs in process (grithstow.gates.tools.run_tests) over a small committed tree.
pytest is replaced where the gate starts it (tools.run_command): the stand-in prints what
the test says, writes the coverage report and leaves the record the gate's own plugin
would leave, so every way a run can end is one test.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from repo_support import REPO_ROOT, Repo, git
from s01_support import commit_files

import grithstow.gates.tools as tools
from grithstow.gates.checkout import Git, Snapshot, Workspace, take_snapshot
from grithstow.gates.collected import OPTIONS
from grithstow.gates.environment import Host, ToolRun, remove_tree
from grithstow.gates.models import GateResult, GateStatus

PASSED = ["setup:passed", "call:passed", "teardown:passed"]
RECURSED = next(item for item in OPTIONS if item.startswith("norecursedirs=")).split(
    "=", 1
)[1]
OPTION_ROWS = [
    ["python_files", "test_*.py", "*_test.py"],
    ["python_classes", "Test"],
    ["python_functions", "test"],
    ["norecursedirs", *RECURSED.split()],
    ["testpaths"],
]
ROW = ["tests/test_app.py", "test_ok"]


def coverage(percent: float, files: Mapping[str, float] | None = None) -> str:
    """coverage.py's JSON report, reduced to what the gate reads."""
    each = {
        name: {"summary": {"percent_covered": value}}
        for name, value in (files or {}).items()
    }
    return json.dumps({"totals": {"percent_covered": percent}, "files": each})


@dataclass(frozen=True, slots=True)
class Pytest:
    """What one pytest run does: its exit code, its output, its record, its report."""

    code: int = 0
    stdout: str = "1 passed in 0.1s\n"
    stderr: str = ""
    rows: list[list[str]] | None = field(default_factory=lambda: [[*ROW, *PASSED]])
    report: str | None = field(default_factory=lambda: coverage(91.5))


GREEN = Pytest()


@dataclass(frozen=True, slots=True)
class Tree:
    path: Path
    snapshot: Snapshot
    base: str
    work: Path


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Tree:
    path = tmp_path_factory.mktemp("cv-tests")
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    test = "def test_ok() -> None:\n    assert True\n"
    base = commit_files(repo, {"src/app.py": "VALUE = 1\n", "tests/test_app.py": test})
    commit_files(repo, {"src/app.py": "VALUE = 2\n"})
    work = tmp_path_factory.mktemp("cv-tests-snapshot")
    host = Host(path, work, REPO_ROOT)
    runner = Git(host)
    snapshot = take_snapshot(runner, path, runner.commit(path, "HEAD"), work)
    return Tree(path, snapshot, base, work)


def workspace_of(tree: Tree, name: str, base: str) -> Workspace:
    work = tree.work / name
    host = Host(tree.path, work, REPO_ROOT)
    return Workspace(host, Git(host), tree.snapshot, base, work)


@pytest.fixture(scope="module")
def plain(tree: Tree) -> Workspace:
    """One workspace for the runs without a base, so the history is fetched once."""
    return workspace_of(tree, "plain", "")


@pytest.fixture(scope="module")
def based(tree: Tree) -> Workspace:
    """The same for the runs against a base commit."""
    return workspace_of(tree, "based", tree.base)


def fresh(workspace: Workspace) -> Workspace:
    """The workspace without the folders a run of the gate makes (and may not remake)."""
    for name in ("cov", "t", "base"):
        remove_tree(workspace.work / name)
    return workspace


def leave(env: Mapping[str, str], rows: list[list[str]]) -> None:
    """What the gate's plugin leaves: the record, ending in the mark it was given."""
    folder = Path(env["PYTHONPATH"])
    (name,) = folder.glob("*.json")
    mark = name.read_text(encoding="utf-8")
    body = {
        "tests": rows,
        "skipped": [],
        "deciding": [],
        "options": OPTION_ROWS,
        "end": mark,
    }
    name.write_text(json.dumps(body), encoding="utf-8")


VERSION = ToolRun(0, "pytest 9.2.0\n", "")


def run_tests(
    workspace: Workspace,
    patch: pytest.MonkeyPatch,
    runs: Sequence[Pytest | None] = (GREEN,),
    *,
    version: ToolRun | None = VERSION,
) -> GateResult:
    """Run the gate; the n-th pytest run does what runs[n] says (the last repeats)."""
    started: list[int] = []

    def run(
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float = 600,
    ) -> ToolRun | None:
        if "--version" in argv:
            return version
        plan = runs[min(len(started), len(runs) - 1)]
        started.append(1)
        if plan is None:
            return None
        if plan.rows is not None:
            leave(env, plan.rows)
        if plan.report is not None:
            target = next(arg for arg in argv if arg.startswith("--cov-report=json:"))
            Path(target.split(":", 1)[1]).write_text(plan.report, encoding="utf-8")
        return ToolRun(plan.code, plan.stdout, plan.stderr)

    patch.setattr(tools, "run_command", run)
    result, _percent = tools.run_tests(fresh(workspace))
    return result


def rules(result: GateResult) -> list[str]:
    return [item.rule for item in result.findings]


@pytest.mark.parametrize(
    "version",
    [ToolRun(0, "nothing\n", ""), ToolRun(2, "pytest 9.2.0\n", ""), None],
    ids=["no-version-number", "version-call-fails", "does-not-start"],
)
def test_pytest_that_gives_no_version_is_a_missing_tool(
    plain: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    version: ToolRun | None,
) -> None:
    result = run_tests(plain, monkeypatch, version=version)

    assert result.status is GateStatus.ERROR
    assert result.detail == "pytest is not installed: tool missing"


def test_a_pytest_that_cannot_start_is_named_as_not_run(
    plain: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run_tests(plain, monkeypatch, [None])

    assert result.status is GateStatus.ERROR
    assert result.detail == "pytest did not run or timed out"


def test_exit_five_is_no_tests_collected(
    plain: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = Pytest(5, "no tests ran in 0.1s\n", rows=[], report=None)

    result = run_tests(plain, monkeypatch, [plan])

    assert result.status is GateStatus.ERROR
    assert "tests.none" in rules(result)
    assert [item.message for item in result.findings if item.rule == "tests.none"] == [
        "no tests collected"
    ]
    assert result.detail == "no tests; no complete coverage report"


def test_an_error_line_is_a_fixture_error_and_a_missing_line_is_counted(
    plain: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = Pytest(
        1,
        "ERROR tests/test_app.py::test_ok - boom\n2 failed, 1 error in 0.1s\n",
        rows=[[*ROW, "setup:passed", "call:failed"]],
    )

    result = run_tests(plain, monkeypatch, [plan])

    assert result.status is GateStatus.FAIL
    assert [(f.rule, f.path, f.message) for f in result.findings] == [
        ("tests.error", "tests/test_app.py", "a test file or fixture has an error"),
        ("tests.failed", None, "3 tests failed, 1 are named"),
    ]


def test_a_run_that_leaves_no_record_is_an_error(
    plain: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run_tests(plain, monkeypatch, [Pytest(rows=None)])

    assert result.status is GateStatus.ERROR
    assert result.detail == "pytest left no complete record of the tests"


def test_a_run_stopped_before_its_end_is_a_failure_with_no_coverage(
    plain: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = Pytest(0, "", rows=[ROW], report=None)

    result = run_tests(plain, monkeypatch, [plan])

    assert result.status is GateStatus.FAIL
    assert rules(result) == ["tests.not_run"]
    assert result.detail == "not every collected test ran to its end; no coverage"


def test_a_run_with_no_summary_line_is_an_error(
    plain: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = Pytest(0, "something else entirely\n")

    result = run_tests(plain, monkeypatch, [plan])

    assert result.status is GateStatus.ERROR
    assert result.detail == "pytest printed no summary line"
