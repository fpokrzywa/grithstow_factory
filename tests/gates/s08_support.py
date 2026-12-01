"""Shared helpers for the S0-8 gate tests (tests/gates/test_s08_*.py). Not a test module.

Assumptions the tests make about the builder (the orchestrator logs them in DECISIONS.md):
G1. The gates run in process through grithstow.gates.runner.run_gates(worktree, base=...,
    project=..., only=..., stage=...) with the existing report shape. The tools are the
    fakes of s01_support (GRITHSTOW_PYTHON: ruff, pyright, pytest) and, unless a test
    says otherwise, the real gitleaks that is on PATH. Installed metadata for the license
    gate is a folder put on sys.path (a full run ignores PYTHONPATH, run_all.sh starts
    python with -I).
G2. A local-stage report holds the six S0-1 gates and `boundary`; a ci-stage report holds
    `product_ci` instead of `boundary` (docs/contracts/gate-result.md).
G3. config/gates.yaml has a profile for `linnake` (a product repository: boundary and the
    commit/branch-name scan apply) and for the factory (`fpokrzywa/grithstow_factory`:
    boundary is not_applicable). The tests never read its schema; they pass
    project="linnake" or project="fpokrzywa/grithstow_factory" to run_gates.
G4. A suppression the diff adds in a file under src/ or tests/ is a Finding whose rule
    starts with "suppression.", whose path is that file and whose line is the line number
    in HEAD. Which gate holds it is not fixed: the tests look at every gate of the report.
G5. A finding about coverage has "coverage" in its rule, names the file in `path`, and is
    held by the `tests` gate.
G6. A license override in config/licenses.yaml has `registry` (a string) and `sha256` (a
    list of lowercase hex digests) next to name, version and spdx (Y3 of S0-1b).
G7. grithstow.gates.product_ci.run_product_ci(host, head_sha, *, has_ci, timeout_s,
    poll_s, clock, sleep) -> GateResult. has_ci False is the profile that says "no CI".
G8. Where a rule name is not fixed by the contract the tests check only its prefix.

Nothing here spells a denylisted term, a working secret or a suppression comment: they are
built at run time from parts (join), as the other tests do.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sys
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest
from repo_support import DENYLIST_PATH, FORBIDDEN_TERMS
from s01_support import (
    FakeTools,
    make_fake_tools,
    make_license_factory,
    set_green_specs,
    write_dist,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import Finding, GateName, GateReport, GateResult
from grithstow.gates.runner import run_gates

PRODUCT = "fpokrzywa/linnake"
FACTORY_PROJECT = "fpokrzywa/grithstow_factory"
REGISTRY = "https://pypi.org/simple"
OTHER_REGISTRY = "https://example.invalid/simple"
LOCAL_GATES: frozenset[str] = frozenset(
    {"lint", "types", "tests", "secrets", "licenses", "forbidden_source", "boundary"}
)


def join(*parts: str) -> str:
    """Text that no scanner can find in this file, because it only exists at run time."""
    return "".join(parts)


def term() -> str:
    """A denylisted term, read from config/denylist.yaml."""
    return FORBIDDEN_TERMS[0]


def secret_value() -> str:
    """A token in the shape gitleaks' GitHub rule detects, different on every call."""
    return join("gh", "p_") + secrets.token_hex(18)


def non_commercial_license() -> str:
    return join("CC-BY", "-NC-4.0")


# The six suppressions a diff must not add (spelled at run time).
SUPPRESSIONS: dict[str, str] = {
    "noqa": join("# no", "qa: F401"),
    "type_ignore": join("# type", ": ignore"),
    "pyright_ignore": join("# pyright", ": ignore[reportAssignmentType]"),
    "pragma_no_cover": join("# pragma", ": no cover"),
    "nosec": join("# no", "sec"),
    "gitleaks_allow": join("# gitleaks", ":allow"),
}
SKIP_MARK = join("pytest.mark.", "skip")


# --- the tools ---------------------------------------------------------------------------


def coverage_files_json(percents: Mapping[str, float]) -> str:
    """coverage.py's JSON report with a per-file summary, as pytest-cov writes it."""
    files: dict[str, object] = {}
    for path, percent in percents.items():
        covered = round(percent)
        files[path] = {
            "executed_lines": [],
            "missing_lines": [],
            "excluded_lines": [],
            "summary": {
                "covered_lines": covered,
                "num_statements": 100,
                "percent_covered": percent,
                "percent_covered_display": f"{percent:.0f}",
                "missing_lines": 100 - covered,
                "excluded_lines": 0,
            },
        }
    average = sum(percents.values()) / len(percents) if percents else 100.0
    totals = {"percent_covered": average, "covered_lines": 0, "num_statements": 0}
    return json.dumps({"meta": {"version": "7"}, "files": files, "totals": totals})


def green_tools(tmp_path: Path, src_files: Sequence[str] = ()) -> FakeTools:
    """Fake ruff, pyright and pytest that report a green run (every src file covered)."""
    tools = make_fake_tools(tmp_path)
    set_green_specs(tools)
    percents = dict.fromkeys(src_files, 100.0)
    tools.set_spec(
        "pytest",
        "run",
        stdout="1 passed\n",
        coverage=coverage_files_json(percents),
    )
    return tools


@contextmanager
def gate_environment(
    tools: FakeTools | None = None,
    *,
    site: Path | None = None,
    gitleaks: str | None = None,
) -> Generator[None]:
    """The process environment the gates read: fake python, real (or given) gitleaks."""
    with pytest.MonkeyPatch.context() as patch:
        if tools is not None:
            patch.setenv("GRITHSTOW_PYTHON", str(tools.python))
        if gitleaks is None:
            patch.delenv("GRITHSTOW_GITLEAKS", raising=False)
        else:
            patch.setenv("GRITHSTOW_GITLEAKS", gitleaks)
        if site is not None:
            patch.setattr(sys, "path", [str(site), *sys.path])
        yield


def local_report(
    worktree: Path,
    base: str | None,
    *,
    project: str = PRODUCT,
    only: Sequence[GateName] | None = None,
) -> GateReport:
    return run_gates(worktree, base=base, project=project, only=only, stage="local")


# --- reading a report ----------------------------------------------------------------------


def result_of(report: GateReport, gate: str) -> GateResult:
    matches = [item for item in report.results if item.gate == gate]
    assert len(matches) == 1, (
        f"expected one {gate} result, the report has {[i.gate for i in report.results]}"
    )
    return matches[0]


def findings_of(report: GateReport, gate: str) -> tuple[Finding, ...]:
    return result_of(report, gate).findings


def every_finding(report: GateReport) -> list[tuple[str, Finding]]:
    return [(item.gate, found) for item in report.results for found in item.findings]


def rules_of(report: GateReport, gate: str) -> list[str]:
    return [found.rule for found in findings_of(report, gate)]


def describe(report: GateReport) -> str:
    return "; ".join(
        f"{item.gate}={item.status.value}"
        f"[{', '.join(sorted({f.rule for f in item.findings}))}] {item.detail}"
        for item in report.results
    )


def text_without_paths(report: GateReport) -> str:
    """Everything a report says except the `path` of a finding (a name of the commit)."""
    parts: list[str] = [report.project, report.story_id, *report.blocked_reasons]
    for item in report.results:
        parts += [item.gate, item.status.value, item.tool, item.tool_version]
        parts.append(item.detail)
        for found in item.findings:
            parts += [found.rule, found.message]
    return "\n".join(parts)


def named_at(findings: Sequence[Finding], path: str, line: int | None) -> list[Finding]:
    return [
        found
        for found in findings
        if found.path == path and (line is None or found.line == line)
    ]


def suppression_findings(report: GateReport) -> list[tuple[str, Finding]]:
    return [
        (gate, found)
        for gate, found in every_finding(report)
        if found.rule.startswith("suppression.")
    ]


# --- uv.lock and licenses --------------------------------------------------------------------

LOCK_HEAD = 'version = 1\nrequires-python = "==3.12.*"\n\n'
REGISTRY_SOURCE = f'source = {{ registry = "{REGISTRY}" }}'


def edge_text(
    name: str, *, marker: str | None = None, extras: Sequence[str] = ()
) -> str:
    parts = [f'name = "{name}"']
    if extras:
        parts.append("extra = [" + ", ".join(json.dumps(item) for item in extras) + "]")
    if marker is not None:
        parts.append(f"marker = {json.dumps(marker)}")
    return "{ " + ", ".join(parts) + " }"


def package_record(
    name: str,
    version: str = "1.0",
    *,
    source: str = REGISTRY_SOURCE,
    edges: Sequence[str] = (),
    extras: Mapping[str, Sequence[str]] | None = None,
    hashes: Sequence[str] = (),
) -> str:
    """One [[package]] record. The first hash is the sdist, the others are wheels."""
    lines = ["[[package]]", f'name = "{name}"', f'version = "{version}"', source]
    if edges:
        lines += ["dependencies = [", *[f"    {item}," for item in edges], "]"]
    if hashes:
        url = f"https://files.example.invalid/{name}-{version}"
        lines.append(f'sdist = {{ url = "{url}.tar.gz", hash = "sha256:{hashes[0]}" }}')
        if len(hashes) > 1:
            lines.append("wheels = [")
            for number, digest in enumerate(hashes[1:], start=1):
                wheel = f'{{ url = "{url}-{number}.whl", hash = "sha256:{digest}" }}'
                lines.append(f"    {wheel},")
            lines.append("]")
    if extras:
        lines += ["", "[package.optional-dependencies]"]
        for extra, items in extras.items():
            lines += [f"{extra} = [", *[f"    {item}," for item in items], "]"]
    return "\n".join(lines) + "\n"


def digest(label: str) -> str:
    """A reproducible SHA-256 hex digest for a made-up artifact."""
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def licenses_factory(
    root: Path, overrides: str, allowed: Sequence[str] = ("MIT",)
) -> Path:
    """A factory root: the real denylist, and a licenses.yaml with the given overrides.

    `overrides` is the YAML text that follows "overrides:" (JSON flow style is fine).
    """
    (root / "config").mkdir(parents=True)
    shutil.copyfile(DENYLIST_PATH, root / "config" / "denylist.yaml")
    listed = "".join(f"  - {item}\n" for item in allowed)
    text = f"allowed:\n{listed}overrides: {overrides}\n"
    (root / "config" / "licenses.yaml").write_text(text, encoding="utf-8")
    return root


def licenses_verdict(
    workdir: Path,
    files: Mapping[str, str],
    dists: Mapping[str, str],
    *,
    factory: Path | None = None,
    version: str = "1.0",
) -> GateResult:
    """The license gate in process on `files`; `dists` maps name -> installed license.

    `workdir` must be new: the tree, the installed metadata and (unless given) the
    factory root are folders under it. A license of "UNKNOWN" is missing metadata.
    """
    tree, site = workdir / "tree", workdir / "site"
    tree.mkdir(parents=True)
    site.mkdir()
    for rel, content in files.items():
        (tree / rel).write_bytes(content.encode("utf-8"))
    for name, license_text in dists.items():
        write_dist(site, name, version, license_text)
    root = factory if factory is not None else make_license_factory(workdir / "factory")
    return run_licenses(tree, root, extra_metadata=str(site))
