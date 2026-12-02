"""CV-fix A: the last gitleaks scan of the secrets gate (every file version, neutral names).

The same in-process run as test_cv_fix_tools_secrets; each test here goes through all
three scans, so a clean run, a leak under a neutral name, a tree with a detached HEAD and
an untracked file, and a content scan that cannot be trusted are the cases.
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


def test_a_clean_run_passes_and_counts_the_file_versions(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = scans(shared, monkeypatch)

    assert result.status is GateStatus.PASS
    assert result.tool == "gitleaks"
    assert result.tool_version == "8.30.1"
    assert result.detail == "2 file versions scanned"


def test_a_leak_found_under_a_neutral_name_is_named_by_the_real_path(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = json.dumps(
        [
            {"RuleID": RULE, "File": "f0000000.txt", "StartLine": 1},
            {"RuleID": RULE, "File": "f9999999.txt", "StartLine": 2},
        ]
    )

    result = scans(shared, monkeypatch, plans={"content": Scan(1, QUIET, report)})

    assert result.status is GateStatus.FAIL
    assert [f.line for f in result.findings] == [1, 2]
    assert result.findings[1].path is None
    assert {f.path for f in result.findings[:1]} <= {"src/app.py", "notes.txt"}


def test_a_detached_head_and_an_untracked_file_are_both_scanned(
    odd_tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host = Host(odd_tree.path, tmp_path / "work", REPO_ROOT)
    work = Workspace(host, Git(host), odd_tree.snapshot, "", tmp_path / "work")

    result = scans(work, monkeypatch)

    assert result.status is GateStatus.PASS
    # two tracked file versions and the one untracked file, each under its own name
    assert result.detail == "3 file versions scanned"


@pytest.mark.parametrize(
    ("plan", "detail"),
    [
        (Scan(4, QUIET), "gitleaks content scan exited 4"),
        (
            Scan(0, "9:00AM INF 5 commits scanned.\n"),
            "gitleaks content scan gave a warning: it may be incomplete",
        ),
    ],
    ids=["exit-four", "wrong-commit-count"],
)
def test_a_content_scan_that_cannot_be_trusted_is_an_error_naming_the_scan(
    shared: Workspace, monkeypatch: pytest.MonkeyPatch, plan: Scan | None, detail: str
) -> None:
    result = scans(shared, monkeypatch, plans={"content": plan})

    assert result.status is GateStatus.ERROR
    assert result.detail == detail
