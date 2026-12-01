"""P1-fix RG-3: an empty scanner ignore file suppresses nothing, so it is no finding.

A .gitleaksignore that the diff adds with no entry line (empty, or only blank lines) gives
no suppression.ignore_file finding. One with any entry line still gives the finding, with
the number of that line. Run in process through run_gates on a scratch repository; the
helpers are in s08_support.py (assumptions G1 to G8 there).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from s08_support import (
    describe,
    gate_environment,
    green_tools,
    local_report,
    suppression_findings,
)

from grithstow.gates.models import Finding, GateReport

IGNORE = ".gitleaksignore"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
USER = ("-c", "user.name=tester", "-c", "user.email=tester@example.invalid")


def git(path: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *USER, "-c", "core.autocrlf=false", *args],
        cwd=path,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout.strip()


def commit(repo: Path, files: dict[str, str], message: str) -> None:
    for rel, text in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)


def report_for(tmp_path: Path, ignore_text: str | None) -> GateReport:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    commit(repo, {"src/app.py": "VALUE = 1\n"}, "base")
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, {} if ignore_text is None else {IGNORE: ignore_text}, "head")
    (tmp_path / "tools").mkdir()
    tools = green_tools(tmp_path / "tools", ["src/app.py"])
    with gate_environment(tools):
        return local_report(repo, base, only=["forbidden_source"])


def ignore_hits(report: GateReport) -> list[Finding]:
    return [
        found
        for _, found in suppression_findings(report)
        if found.rule == "suppression.ignore_file"
    ]


@pytest.mark.parametrize(
    "text", ["", "\n", "\n\n\n", "   \n\t\n"], ids=["empty", "one", "blanks", "spaces"]
)
def test_an_empty_ignore_file_is_no_finding(tmp_path: Path, text: str) -> None:
    report = report_for(tmp_path, text)

    assert ignore_hits(report) == [], describe(report)


def test_an_ignore_file_with_an_entry_is_a_finding_at_its_line(tmp_path: Path) -> None:
    report = report_for(tmp_path, "src/app.py:generic-api-key:1\n")

    hits = ignore_hits(report)
    assert [(h.path, h.line) for h in hits] == [(IGNORE, 1)], describe(report)


def test_the_finding_names_the_entry_line_after_blank_lines(tmp_path: Path) -> None:
    report = report_for(tmp_path, "\n\nsrc/app.py:generic-api-key:1\n")

    hits = ignore_hits(report)
    # Today every added line is named, blank ones too; the entry line must be there.
    assert (IGNORE, 3) in [(h.path, h.line) for h in hits], describe(report)


def test_no_ignore_file_is_no_finding(tmp_path: Path) -> None:
    report = report_for(tmp_path, None)

    assert ignore_hits(report) == [], describe(report)
