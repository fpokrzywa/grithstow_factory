"""S0-1 criteria 1 to 3: the forbidden-source scan, driven through tools/gates/run_all.sh.

Terms come from config/denylist.yaml at run time. Exemptions are checked against the
SHA-256 of each line (UTF-8, trailing whitespace removed) at the exact path.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any, cast

import pytest
import yaml
from repo_support import (
    CONTRACT_SCAN_PATH,
    DENYLIST_PATH,
    FORBIDDEN_SOURCE_COUNT,
    FORBIDDEN_TERMS,
    REPO_ROOT,
    GateRun,
    Repo,
    gate_findings,
    load_yaml_mapping,
)
from s01_support import copy_factory, run_copy_gates

TERM_RULE_BY_KIND: dict[str, str] = {
    "import": "forbidden_source.word",
    "from": "forbidden_source.word",
    "comment": "forbidden_source.word",
    "path": "forbidden_source.path",
    "dependency": "forbidden_source.dependency",
}

CONTRACT_ROW = re.compile(r"^\| ([^|\s]+) \| (\d+) \| ([0-9a-f]{12}) \|$")


def offending_layout(kind: str, term: str) -> dict[str, str]:
    """One file (or directory component) carrying the term in the given form."""
    if kind == "import":
        return {"module_import.py": f"import {term}\n"}
    if kind == "from":
        return {"module_from.py": f"from {term} import thing\n"}
    if kind == "comment":
        return {"module_comment.py": f"# notes about {term}\n"}
    if kind == "path":
        return {f"{term}/readme.txt": "placeholder\n"}
    assert kind == "dependency", kind
    return {
        "pyproject.toml": (
            '[project]\nname = "fixture"\nversion = "0.0.1"\n'
            f'dependencies = ["{term}==1.0"]\n'
        )
    }


def line_sha256(rel: str, line_no: int) -> str:
    lines = (REPO_ROOT / rel).read_bytes().decode("utf-8").split("\n")
    return hashlib.sha256(lines[line_no - 1].rstrip().encode("utf-8")).hexdigest()


def contract_exemptions() -> list[dict[str, str]]:
    """The 8 rows of docs/contracts/forbidden-source-scan.md, with full hashes."""
    entries: list[dict[str, str]] = []
    for line in CONTRACT_SCAN_PATH.read_text(encoding="utf-8").splitlines():
        match = CONTRACT_ROW.match(line)
        if match is None:
            continue
        rel, line_no, prefix = match[1], int(match[2]), match[3]
        full = line_sha256(rel, line_no)
        assert full.startswith(prefix), (
            f"contract row {rel}:{line_no} does not hash to {prefix}"
        )
        entries.append({"path": rel, "sha256": full})
    assert len(entries) == 8, f"contract table has {len(entries)} rows, expected 8"
    return entries


def pairs(entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return sorted((str(e["path"]), str(e["sha256"])) for e in entries)


def word_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        f
        for f in gate_findings(report, "forbidden_source")
        if f["rule"].endswith(".word")
    ]


def base_denylist() -> dict[str, Any]:
    data = load_yaml_mapping(DENYLIST_PATH)
    data["exemptions"] = contract_exemptions()
    return data


def write_denylist(repo: Repo, data: dict[str, Any]) -> None:
    repo.write(
        "config/denylist.yaml",
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
    )


def assert_failed_with_report(result: GateRun) -> dict[str, Any]:
    assert result.returncode != 0, f"expected a non-zero exit\n{result.output}"
    assert result.report is not None, "run_all.sh wrote no JSON report"
    assert result.report["passed"] is False
    return result.report


@pytest.mark.parametrize("kind", tuple(TERM_RULE_BY_KIND))
@pytest.mark.parametrize("index", range(len(FORBIDDEN_TERMS)))
def test_each_forbidden_term_fails_with_rule_named(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    kind: str,
    index: int,
) -> None:
    term = FORBIDDEN_TERMS[index]
    layout = offending_layout(kind, term)
    repo = new_repo(f"{kind}-{index}")
    for rel, text in layout.items():
        repo.write(rel, text)
    repo.commit()

    report = assert_failed_with_report(run_gates(repo.path, only=["forbidden_source"]))

    expected_rule = TERM_RULE_BY_KIND[kind]
    findings = gate_findings(report, "forbidden_source")
    matching = [f for f in findings if f["rule"] == expected_rule]
    assert matching, f"no {expected_rule} finding; got {[f['rule'] for f in findings]}"
    marker = f"term {index + 1} of {FORBIDDEN_SOURCE_COUNT}"
    assert any(marker in f["message"] for f in matching), f"message lacks '{marker}'"
    if kind == "path":
        assert any(term in str(f["path"]) for f in matching)
    else:
        (rel,) = layout
        assert any(f["path"] == rel for f in matching), f"no finding on {rel}"
        assert all(isinstance(f["line"], int) for f in matching)
    assert any("forbidden_source" in reason for reason in report["blocked_reasons"])


@pytest.mark.parametrize("index", range(len(FORBIDDEN_TERMS)))
@pytest.mark.parametrize("spelling", ["upper", "joined"])
def test_case_and_joined_spellings_fail(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    index: int,
    spelling: str,
) -> None:
    term = FORBIDDEN_TERMS[index]
    variant = term.upper() if spelling == "upper" else term.replace("_", "")
    repo = new_repo(f"spelling-{spelling}-{index}")
    repo.write("spelled.py", f"import {variant}\n")
    repo.commit()

    report = assert_failed_with_report(run_gates(repo.path, only=["forbidden_source"]))

    assert any(
        f["rule"] == "forbidden_source.word"
        for f in gate_findings(report, "forbidden_source")
    )


def lookalike_lines() -> list[str]:
    lines = [
        "import shift",
        "from shim import loader",
        "# shift and shim",
        "ShiftClient = 1",
        "ShimLoader = 2",
        "SHIFT_LIMIT = 3",
        'digest = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"',
        'accent = "#1f6feb"',
        'shade = "#f0a1c3"',
    ]
    for term in FORBIDDEN_TERMS:
        lowered = term.lower()
        lines.append(f'color = "#{term[:3]}123"')
        lines.append(f"{term}123 = 4")
        lines.append(f"import py{lowered}")
        lines.append(f"import {lowered}lib")
    return lines


def test_lookalikes_pass(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    repo = new_repo("lookalikes")
    repo.write("lookalikes.py", "\n".join(lookalike_lines()) + "\n")
    repo.commit()

    result = run_gates(repo.path, only=["forbidden_source"])

    # Changed for S0-1 B12: a --only run is partial, so it never reports passed=true.
    assert result.returncode == 0, result.output
    assert result.report is not None
    assert result.report["passed"] is False
    assert gate_findings(result.report, "forbidden_source") == []


def test_repo_tree_passes_with_exactly_the_bootstrap_exemptions(
    run_gates: Callable[..., GateRun],
) -> None:
    exemptions: object = load_yaml_mapping(DENYLIST_PATH).get("exemptions")
    assert isinstance(exemptions, list), "config/denylist.yaml has no exemptions list"
    assert pairs(cast(list[dict[str, Any]], exemptions)) == pairs(contract_exemptions())

    result = run_gates(REPO_ROOT, only=["forbidden_source"], base="HEAD")

    # Changed for S0-1 B12: a --only run is partial, so it never reports passed=true.
    assert result.returncode == 0, result.output
    assert result.report is not None
    assert result.report["passed"] is False


def factory_scan(
    tmp_path: Path, name: str, edit: Callable[[Repo], None]
) -> tuple[CompletedProcess[str], dict[str, Any] | None]:
    """Commit an edit in a copy of this factory, then run its forbidden-source gate.

    Exemptions apply only to the factory repo (S0-1 B11), so exempt-file cases must
    run in a factory copy, never in a throwaway repo.
    """
    factory = copy_factory(tmp_path / name)
    repo = Repo(factory)
    edit(repo)
    repo.commit()
    return run_copy_gates(
        factory,
        tmp_path / f"{name}-report.json",
        tmp_path / f"{name}-state",
        ["forbidden_source"],
    )


def assert_factory_failed(
    proc: CompletedProcess[str], report: dict[str, Any] | None
) -> dict[str, Any]:
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0, f"expected a non-zero exit\n{output}"
    assert report is not None, f"run_all.sh wrote no JSON report\n{output}"
    assert report["passed"] is False
    return report


def test_new_offending_line_in_exempt_file_fails(tmp_path: Path) -> None:
    original = (
        (REPO_ROOT / "AGENTS.md").read_bytes().decode("utf-8").replace("\r\n", "\n")
    )
    original = original.rstrip("\n")
    new_line = len(original.split("\n")) + 2

    def append_offending_line(repo: Repo) -> None:
        repo.write("AGENTS.md", f"{original}\n\nimport {FORBIDDEN_TERMS[0]}\n")

    proc, report = factory_scan(tmp_path, "exempt-new-line", append_offending_line)

    flagged = word_findings(assert_factory_failed(proc, report))
    assert [(f["path"], f["line"]) for f in flagged] == [("AGENTS.md", new_line)]


def test_stale_exemption_fails(tmp_path: Path) -> None:
    lines = (
        (REPO_ROOT / "AGENTS.md")
        .read_bytes()
        .decode("utf-8")
        .replace("\r\n", "\n")
        .split("\n")
    )
    assert any(term in lines[5] for term in FORBIDDEN_TERMS), "AGENTS.md line 6 moved"
    lines[5] = "- Never import, copy, port, or derive code from the listed sources."

    def change_exempt_line(repo: Repo) -> None:
        repo.write("AGENTS.md", "\n".join(lines))

    proc, report = factory_scan(tmp_path, "stale-exemption", change_exempt_line)

    report = assert_factory_failed(proc, report)
    assert word_findings(report) == []
    blob = json.dumps(report).lower()
    assert "stale" in blob or "exemption" in blob, "no stale-exemption finding reported"


def test_exemption_covers_only_its_own_path(tmp_path: Path) -> None:
    lines = (
        (REPO_ROOT / "AGENTS.md")
        .read_bytes()
        .decode("utf-8")
        .replace("\r\n", "\n")
        .split("\n")
    )

    def copy_exempt_line_elsewhere(repo: Repo) -> None:
        repo.write("notes.md", lines[5] + "\n")

    proc, report = factory_scan(
        tmp_path, "same-line-other-path", copy_exempt_line_elsewhere
    )

    report = assert_factory_failed(proc, report)
    assert [(f["path"], f["line"]) for f in word_findings(report)] == [("notes.md", 1)]


def base_then_head(
    new_repo: Callable[[str], Repo],
    name: str,
    mutate: Callable[[dict[str, Any]], None] | None,
) -> tuple[Repo, str]:
    repo = new_repo(name)
    base = base_denylist()
    write_denylist(repo, base)
    base_sha = repo.commit("base")
    head = copy.deepcopy(base)
    if mutate is not None:
        mutate(head)
    write_denylist(repo, head)
    repo.commit("head")
    return repo, base_sha


def test_added_exemption_is_weakened(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    def add_exemption(data: dict[str, Any]) -> None:
        data["exemptions"].append({"path": "AGENTS.md", "sha256": "0" * 64})

    repo, base_sha = base_then_head(new_repo, "added-exemption", add_exemption)

    result = run_gates(repo.path, only=["forbidden_source"], base=base_sha)

    assert result.returncode != 0, result.output
    assert "denylist.weakened" in json.dumps(result.report), result.output


def test_removed_term_is_weakened(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    def drop_first_term(data: dict[str, Any]) -> None:
        data["forbidden_sources"] = data["forbidden_sources"][1:]

    repo, base_sha = base_then_head(new_repo, "removed-term", drop_first_term)

    result = run_gates(repo.path, only=["forbidden_source"], base=base_sha)

    assert result.returncode != 0, result.output
    assert "denylist.weakened" in json.dumps(result.report), result.output


def test_unchanged_denylist_is_not_weakened(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    repo, base_sha = base_then_head(new_repo, "unchanged-denylist", None)

    result = run_gates(repo.path, only=["forbidden_source"], base=base_sha)

    assert result.report is not None, result.output
    assert "denylist.weakened" not in json.dumps(result.report)
