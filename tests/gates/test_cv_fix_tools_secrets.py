"""CV-fix A: the secrets gate refuses a gitleaks run it cannot account for.

The gate runs in process (grithstow.gates.tools.run_secrets) over a small committed tree.
gitleaks is replaced where the gate starts it (tools.run_command): the stand-in answers
`version`, then each of the three scans (the files, the commits, every file version under
a neutral name) with what the test says, and writes the report where it is told to.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from repo_support import REPO_ROOT, Repo, git
from s01_support import commit_files

import grithstow.gates.tools as tools
from grithstow.gates.checkout import Git, Snapshot, Workspace, take_snapshot
from grithstow.gates.environment import Host, ToolRun
from grithstow.gates.models import GateResult, GateStatus

CLEAN = "[]"
VERSION = ToolRun(0, "8.30.1\n", "")
QUIET = "9:00AM INF 1 commits scanned.\n"
RULE = "github-pat"


@dataclass(frozen=True, slots=True)
class Scan:
    """What one gitleaks scan does: its exit code, its log and the report it writes."""

    code: int = 0
    stderr: str = ""
    report: str | None = CLEAN


GREEN = Scan()
CONTENT_GREEN = Scan(stderr=QUIET)


@dataclass(frozen=True, slots=True)
class Tree:
    path: Path
    snapshot: Snapshot
    work: Path


def make_tree(
    factory: pytest.TempPathFactory,
    name: str,
    *,
    detached: bool = False,
    untracked: Mapping[str, str] | None = None,
) -> Tree:
    path = factory.mktemp(name)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    commit_files(repo, {"src/app.py": "VALUE = 1\n", "notes.txt": "plain notes\n"})
    if detached:
        git(path, "checkout", "-q", "--detach")
    for rel, text in (untracked or {}).items():
        repo.write(rel, text)
    work = factory.mktemp(f"{name}-work")
    host = Host(path, work, REPO_ROOT)
    runner = Git(host)
    snapshot = take_snapshot(runner, path, runner.commit(path, "HEAD"), work)
    return Tree(path, snapshot, work)


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Tree:
    return make_tree(tmp_path_factory, "cv-secrets")


@pytest.fixture(scope="module")
def odd_tree(tmp_path_factory: pytest.TempPathFactory) -> Tree:
    """A detached HEAD (no branch name) and an untracked file that is not ignored."""
    return make_tree(
        tmp_path_factory,
        "cv-secrets-odd",
        detached=True,
        untracked={"scratch/left-over.txt": "left over\n"},
    )


@pytest.fixture(scope="module")
def shared(tree: Tree) -> Workspace:
    """One workspace for the tests that need the history, so it is fetched once."""
    host = Host(tree.path, tree.work / "shared", REPO_ROOT)
    return Workspace(host, Git(host), tree.snapshot, "", tree.work / "shared")


def fresh(workspace: Workspace) -> Workspace:
    """The workspace without the folders a run of the gate makes (and may not remake)."""
    for name in ("leaks", "neutral", "metadata"):
        shutil.rmtree(workspace.work / name, ignore_errors=True)
    return workspace


def scans(
    workspace: Workspace,
    patch: pytest.MonkeyPatch,
    *,
    version: ToolRun | None = VERSION,
    factory: Path = REPO_ROOT,
    plans: Mapping[str, Scan | None] | None = None,
) -> GateResult:
    """Run the gate with gitleaks answering as the arguments say."""
    patch.setenv("GRITHSTOW_GITLEAKS", sys.executable)
    chosen: dict[str, Scan | None] = {
        "files": GREEN,
        "history": GREEN,
        "content": CONTENT_GREEN,
        **(plans or {}),
    }

    def run(
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float = 600,
    ) -> ToolRun | None:
        if argv[1] == "version":
            return version
        if argv[1] == "dir":
            plan = chosen["files"]
        elif argv[argv.index("--log-opts") + 1].endswith(" files"):
            plan = chosen["content"]
        else:
            plan = chosen["history"]
        if plan is None:
            return None
        if plan.report is not None:
            Path(argv[argv.index("--report-path") + 1]).write_text(
                plan.report, encoding="utf-8"
            )
        return ToolRun(plan.code, "", plan.stderr)

    patch.setattr(tools, "run_command", run)
    return tools.run_secrets(fresh(workspace), factory)


def leak(name: str, rule: str = RULE, line: int = 3) -> str:
    return json.dumps([{"RuleID": rule, "File": name, "StartLine": line}])


def test_a_missing_gitleaks_is_a_missing_tool(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host = Host(tree.path, tmp_path / "work", REPO_ROOT)
    work = Workspace(host, Git(host), tree.snapshot, "", tmp_path / "work")
    monkeypatch.setenv("GRITHSTOW_GITLEAKS", str(tmp_path / "elsewhere" / "none"))

    result = tools.run_secrets(work, REPO_ROOT)

    assert result.status is GateStatus.ERROR
    assert result.detail == "gitleaks is not installed: tool missing"


@pytest.mark.parametrize(
    "version",
    [ToolRun(1, "8.30.1\n", ""), ToolRun(0, "no number\n", ""), None],
    ids=["version-call-fails", "no-version-number", "does-not-start"],
)
def test_gitleaks_that_reports_no_version_is_an_error(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch, version: ToolRun | None
) -> None:
    result = scans(shared, monkeypatch, version=version)

    assert result.status is GateStatus.ERROR
    assert result.detail == "gitleaks did not report a version"


def test_a_factory_without_the_gitleaks_config_is_an_error(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = scans(shared, monkeypatch, factory=tmp_path)

    assert result.status is GateStatus.ERROR
    assert result.detail == "our gitleaks config or ignore file is missing"
    assert result.tool_version == ""


@pytest.mark.parametrize(
    ("name", "plan", "detail"),
    [
        ("files", Scan(2), "gitleaks files scan exited 2"),
        ("files", None, "gitleaks files scan did not run or timed out"),
        ("history", Scan(3), "gitleaks history scan exited 3"),
        ("history", None, "gitleaks history scan did not run or timed out"),
    ],
)
def test_a_scan_that_exits_oddly_or_cannot_start_is_an_error_naming_the_scan(
    shared: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    plan: Scan | None,
    detail: str,
) -> None:
    result = scans(shared, monkeypatch, plans={name: plan})

    assert result.status is GateStatus.ERROR
    assert result.detail == detail
    assert result.tool_version == "8.30.1"


@pytest.mark.parametrize(
    ("name", "plan"),
    [
        ("files", Scan(0, "something went wrong\n")),
        ("history", Scan(0, "9:00AM ERR could not read a commit\n")),
    ],
    ids=[
        "files-stray-line",
        "history-error-line",
    ],
)
def test_a_scan_whose_log_says_something_was_left_out_is_an_error(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch, name: str, plan: Scan
) -> None:
    result = scans(shared, monkeypatch, plans={name: plan})

    assert result.status is GateStatus.ERROR
    assert result.detail == (
        f"gitleaks {name} scan gave a warning: it may be incomplete"
    )


@pytest.mark.parametrize(
    "report",
    [
        None,
        "",
        "not json",
        "{}",
        '[{"File": "a", "StartLine": 1}]',
        '[{"RuleID": "", "File": "a", "StartLine": 1}]',
        '[{"RuleID": "x", "StartLine": 1}]',
        '[{"RuleID": "x", "File": "a", "StartLine": "1"}]',
        "[3]",
    ],
    ids=[
        "no-report",
        "empty-report",
        "not-json",
        "not-a-list",
        "no-rule",
        "empty-rule",
        "no-file",
        "line-is-text",
        "item-not-an-object",
    ],
)
def test_a_files_scan_that_leaves_no_complete_report_is_an_error(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch, report: str | None
) -> None:
    name = "files"
    quiet = ""

    result = scans(shared, monkeypatch, plans={name: Scan(0, quiet, report)})

    assert result.status is GateStatus.ERROR
    assert result.detail == f"gitleaks {name} scan left no complete report"


@pytest.mark.parametrize(
    ("code", "report", "detail"),
    [
        (1, CLEAN, "gitleaks exited 1 with 0 findings: they disagree"),
        (0, leak("notes.txt"), "gitleaks exited 0 with 1 findings: they disagree"),
    ],
)
def test_an_exit_code_that_disagrees_with_the_findings_is_an_error(
    shared: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    report: str,
    detail: str,
) -> None:
    result = scans(shared, monkeypatch, plans={"files": Scan(code, "", report)})

    assert result.status is GateStatus.ERROR
    assert result.detail == detail


def test_a_leak_in_a_file_of_the_copy_is_named_by_its_path_and_line(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = leak(str(Path("tree") / "notes.txt"), line=7)

    result = scans(shared, monkeypatch, plans={"files": Scan(1, "", report)})

    assert result.status is GateStatus.FAIL
    assert [(f.rule, f.path, f.line) for f in result.findings] == [
        ("secret.github-pat", "notes.txt", 7)
    ]
    assert result.findings[0].message == "possible secret (value redacted)"


def test_a_leak_in_a_file_the_commit_does_not_have_loses_its_path(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = leak("elsewhere/ghost.txt")

    result = scans(shared, monkeypatch, plans={"files": Scan(1, "", report)})

    assert result.status is GateStatus.FAIL
    assert [(f.rule, f.path) for f in result.findings] == [("secret.github-pat", None)]


def test_a_rule_gitleaks_does_not_have_becomes_the_unnamed_rule(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = leak(str(Path("tree") / "notes.txt"), rule="made-up-rule")

    result = scans(shared, monkeypatch, plans={"files": Scan(1, "", report)})

    assert [f.rule for f in result.findings] == ["secret.unnamed"]


def test_a_leak_in_the_history_is_named_only_for_a_path_a_commit_touched(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = json.dumps(
        [
            {"RuleID": RULE, "File": "src/app.py", "StartLine": 1},
            {"RuleID": RULE, "File": "never/touched.py", "StartLine": 2},
        ]
    )

    result = scans(shared, monkeypatch, plans={"history": Scan(1, "", report)})

    assert result.status is GateStatus.FAIL
    assert [(f.path, f.line) for f in result.findings] == [
        ("src/app.py", 1),
        (None, 2),
    ]
