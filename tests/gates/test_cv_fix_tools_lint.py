"""CV-fix A: the lint gate refuses every report it cannot trust, and says why.

The gate runs in process (grithstow.gates.tools.run_lint) over a small committed tree.
The programs it would start are replaced where it starts them (tools.run_command), so
each test chooses what ruff prints and how it exits. Every refusal is ERROR with a fixed
detail that holds none of the tool's own words.
"""

from __future__ import annotations

import json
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

Reply = ToolRun | Exception | None


@dataclass(frozen=True, slots=True)
class Tree:
    """A committed tree and the one snapshot of it that every test of the module uses."""

    path: Path
    snapshot: Snapshot


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Tree:
    path = tmp_path_factory.mktemp("cv-lint")
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    commit_files(Repo(path), {"src/app.py": "VALUE = 1\n"})
    work = tmp_path_factory.mktemp("cv-lint-snapshot")
    host = Host(path, work, REPO_ROOT)
    runner = Git(host)
    return Tree(path, take_snapshot(runner, path, runner.commit(path, "HEAD"), work))


GREEN: dict[str, Reply] = {
    "version": ToolRun(0, "ruff 0.12.0\n", ""),
    "check": ToolRun(0, "[]", ""),
    "format": ToolRun(0, "", ""),
    "rule": ToolRun(0, json.dumps([{"code": "F401"}, {"code": "E402"}]), ""),
}


def lint(
    tree: Tree, patch: pytest.MonkeyPatch, tmp_path: Path, **replies: Reply
) -> GateResult:
    """Run the gate with ruff answering as `replies` say (green for the others)."""
    answers = {**GREEN, **replies}

    def run(
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float = 600,
    ) -> ToolRun | None:
        step = "version" if "--version" in argv else argv[3]
        reply = answers[step]
        if isinstance(reply, Exception):
            raise reply
        return reply

    patch.setattr(tools, "run_command", run)
    host = Host(tree.path, tmp_path / "work", REPO_ROOT)
    work = Workspace(host, Git(host), tree.snapshot, "", tmp_path / "work")
    return tools.run_lint(work, REPO_ROOT)


def finding(code: str = "F401", filename: str = "src/app.py") -> dict[str, object]:
    return {
        "code": code,
        "filename": filename,
        "location": {"row": 1, "column": 1},
        "message": "a finding",
    }


def listed(*items: object) -> ToolRun:
    return ToolRun(1, json.dumps(list(items)), "")


def test_a_green_run_passes(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(tree, monkeypatch, tmp_path)

    assert result.status is GateStatus.PASS
    assert result.tool == "ruff"
    assert result.tool_version == "0.12.0"
    assert result.findings == ()


@pytest.mark.parametrize(
    "reply",
    [
        ToolRun(0, "no number here\n", ""),
        ToolRun(3, "ruff 0.12.0\n", ""),
        None,
    ],
    ids=["no-version-number", "version-call-fails", "does-not-start"],
)
def test_ruff_that_gives_no_version_is_a_missing_tool(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: Reply
) -> None:
    result = lint(tree, monkeypatch, tmp_path, version=reply)

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff is not installed: tool missing"


def test_an_unusable_python_is_a_missing_tool(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(tmp_path / "no-such-python"))

    result = lint(tree, monkeypatch, tmp_path)

    assert result.status is GateStatus.ERROR
    assert result.detail == "no usable python outside the checkout: tool missing"


@pytest.mark.parametrize(
    ("step", "code"),
    [("check", 2), ("format", 3), ("check", 127)],
)
def test_a_ruff_exit_code_outside_zero_and_one_is_an_error(
    tree: Tree,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    step: str,
    code: int,
) -> None:
    result = lint(tree, monkeypatch, tmp_path, **{step: ToolRun(code, "[]", "")})

    assert result.status is GateStatus.ERROR
    assert result.detail == f"ruff {step} exited {code}"


@pytest.mark.parametrize("step", ["check", "format"])
def test_a_ruff_that_cannot_start_is_named_as_not_run(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str
) -> None:
    result = lint(tree, monkeypatch, tmp_path, **{step: None})

    assert result.status is GateStatus.ERROR
    assert result.detail == f"ruff {step} did not run or timed out"


@pytest.mark.parametrize("step", ["check", "format"])
def test_a_warning_on_stderr_makes_the_report_untrustworthy(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str
) -> None:
    reply = ToolRun(0, "[]", "warning: something\n")

    result = lint(tree, monkeypatch, tmp_path, **{step: reply})

    assert result.status is GateStatus.ERROR
    assert result.detail == (
        f"ruff {step} gave a warning, so its report may be incomplete"
    )


def test_a_check_report_that_is_not_json_is_unreadable(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(tree, monkeypatch, tmp_path, check=ToolRun(1, "{not json", ""))

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff check printed an unreadable report"


@pytest.mark.parametrize(
    "report",
    [
        {"code": "F401"},
        [1],
        [{**finding(), "filename": ""}],
        [{**finding(), "filename": 7}],
        [{**finding(), "location": None}],
        [{**finding(), "location": {"row": "1"}}],
        [{**finding(), "location": {"row": True}}],
    ],
    ids=[
        "not-a-list",
        "item-not-an-object",
        "empty-filename",
        "filename-not-text",
        "no-location",
        "row-is-text",
        "row-is-a-bool",
    ],
)
def test_a_malformed_check_report_is_unreadable(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, report: object
) -> None:
    reply = ToolRun(1, json.dumps(report), "")

    result = lint(tree, monkeypatch, tmp_path, check=reply)

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff check printed an unreadable report"


def test_a_malformed_format_report_is_unreadable_and_keeps_the_check_findings(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(
        tree,
        monkeypatch,
        tmp_path,
        check=listed(finding()),
        format=ToolRun(1, "[1]", ""),
    )

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff format printed an unreadable report"
    assert [item.rule for item in result.findings] == ["lint.F401"]


def test_exit_one_without_findings_is_a_disagreement(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(tree, monkeypatch, tmp_path, check=ToolRun(1, "[]", ""))

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff exited 1 with 0 findings: they disagree"


def test_exit_zero_with_findings_is_a_disagreement_that_keeps_the_findings(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply = ToolRun(0, json.dumps([finding()]), "")

    result = lint(tree, monkeypatch, tmp_path, check=reply)

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff exited 0 with 1 findings: they disagree"
    assert [item.rule for item in result.findings] == ["lint.F401"]


def test_a_format_finding_follows_the_check_findings(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(
        tree,
        monkeypatch,
        tmp_path,
        check=listed(finding("E402")),
        format=listed(finding()),
    )

    assert result.status is GateStatus.FAIL
    assert [item.rule for item in result.findings] == ["lint.E402", "lint.format"]
    assert {item.path for item in result.findings} == {"src/app.py"}
    assert {item.line for item in result.findings} == {1}


def test_a_code_that_ruff_does_not_list_becomes_the_syntax_rule(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(tree, monkeypatch, tmp_path, check=listed(finding("Z999")))

    assert result.status is GateStatus.FAIL
    assert [item.rule for item in result.findings] == ["lint.syntax"]


def test_a_finding_in_a_file_the_commit_does_not_have_loses_its_path(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply = listed(finding("F401", "ghost.py"))

    result = lint(tree, monkeypatch, tmp_path, check=reply)

    assert result.status is GateStatus.FAIL
    assert [(item.rule, item.path) for item in result.findings] == [("lint.F401", None)]


def test_a_failing_rule_list_is_an_error_that_names_the_call(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(
        tree,
        monkeypatch,
        tmp_path,
        check=listed(finding()),
        rule=ToolRun(2, "[]", ""),
    )

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff rule exited 2"


def test_a_rule_list_that_cannot_run_is_an_error_that_names_the_call(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(tree, monkeypatch, tmp_path, check=listed(finding()), rule=None)

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff rule did not run or timed out"


def test_a_rule_list_with_a_warning_may_be_incomplete(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(
        tree,
        monkeypatch,
        tmp_path,
        check=listed(finding()),
        rule=ToolRun(0, "[]", "warning: partial\n"),
    )

    assert result.status is GateStatus.ERROR
    assert result.detail == "ruff rule gave a warning, so its list may be incomplete"


def test_a_crash_inside_the_gate_is_an_error_not_a_pass(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = lint(tree, monkeypatch, tmp_path, check=RuntimeError("{secret}"))

    assert result.status is GateStatus.ERROR
    assert result.tool == "grithstow"
    assert result.detail == "crashed (RuntimeError)"
