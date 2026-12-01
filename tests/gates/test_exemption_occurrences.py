"""S0-1 B11: one exemption covers one occurrence, and only the running factory has exemptions.

The occurrence test runs a committed copy of this factory with its own tools: the copy is
the running factory for that run, so its exemption list really applies. The product and
forged-factory tests run the real factory's gates on fixture trees; a tree that merely
contains the factory marker file, or a product tree, gets no exemptions.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from repo_support import (
    FORBIDDEN_TERMS,
    REPO_ROOT,
    GateRun,
    Repo,
    gate_findings,
    gate_result,
    git,
)
from s01_support import commit_files, copy_factory, run_copy_gates

AGENTS_LINE_SIX = 5


def agents_exempt_line() -> str:
    text = (REPO_ROOT / "AGENTS.md").read_bytes().decode("utf-8")
    lines = text.replace("\r\n", "\n").split("\n")
    assert any(term in lines[AGENTS_LINE_SIX] for term in FORBIDDEN_TERMS), (
        "AGENTS.md line 6 moved"
    )
    return lines[AGENTS_LINE_SIX]


def word_hits(findings: list[dict[str, object]]) -> list[tuple[object, object]]:
    return [
        (item["path"], item["line"])
        for item in findings
        if item["rule"] == "forbidden_source.word"
    ]


def test_a_second_identical_line_in_an_exempt_file_is_flagged(tmp_path: Path) -> None:
    copy = copy_factory(tmp_path / "factory")
    agents = copy / "AGENTS.md"
    exempt = agents.read_bytes().decode("utf-8").replace("\r\n", "\n")
    lines = exempt.split("\n")
    assert lines[AGENTS_LINE_SIX] == agents_exempt_line()
    body = "\n".join(lines).rstrip("\n")
    new_line = len(body.split("\n")) + 1
    agents.write_bytes(f"{body}\n{agents_exempt_line()}\n".encode())
    git(copy, "add", "-f", "-A")
    git(copy, "commit", "-q", "-m", "duplicate the exempt line")

    proc, report = run_copy_gates(
        copy, tmp_path / "report.json", tmp_path / "state", ["forbidden_source"]
    )

    assert report is not None, proc.stdout + proc.stderr
    flagged = word_hits(gate_findings(report, "forbidden_source"))
    assert flagged == [("AGENTS.md", new_line)], flagged


def test_unchanged_factory_copy_passes_its_forbidden_source_gate(
    tmp_path: Path,
) -> None:
    copy = copy_factory(tmp_path / "factory")

    proc, report = run_copy_gates(
        copy, tmp_path / "report.json", tmp_path / "state", ["forbidden_source"]
    )

    assert report is not None, proc.stdout + proc.stderr
    assert gate_result(report, "forbidden_source")["status"] == "pass", (
        proc.stdout + proc.stderr
    )


def test_a_tree_that_claims_to_be_the_factory_gets_no_exemptions(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("forged-factory")
    commit_files(
        repo,
        {
            "src/grithstow/gates/__init__.py": "",
            "AGENTS.md": agents_exempt_line() + "\n",
        },
    )

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    flagged = word_hits(gate_findings(result.report, "forbidden_source"))
    assert ("AGENTS.md", 1) in flagged, result.output


def test_a_product_tree_gets_no_factory_exemptions(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("product-tree")
    commit_files(repo, {"AGENTS.md": agents_exempt_line() + "\n"})

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    flagged = word_hits(gate_findings(result.report, "forbidden_source"))
    assert ("AGENTS.md", 1) in flagged, result.output
