"""Gate result types (docs/contracts/gate-result.md) and their JSON form."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

GateName = Literal[
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
    "product_ci",
]

SCHEMA_VERSION = 1


class GateStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"  # tool missing, crashed, timed out or unreadable output
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    rule: str
    path: str | None
    line: int | None
    message: str  # never contains a secret value


class GateError(Exception):
    """A gate could not run (unreadable input, bad base ref): status ERROR."""

    def __init__(self, message: str, findings: tuple[Finding, ...] = ()) -> None:
        super().__init__(message)
        self.findings = findings


@dataclass(frozen=True, slots=True, kw_only=True)
class GateResult:
    gate: GateName
    status: GateStatus
    tool: str
    tool_version: str
    seconds: float
    findings: tuple[Finding, ...] = ()
    detail: str = ""

    @property
    def is_green(self) -> bool:
        return self.status in (GateStatus.PASS, GateStatus.NOT_APPLICABLE)


@dataclass(frozen=True, slots=True, kw_only=True)
class GateReport:
    schema_version: int
    project: str
    story_id: str
    base_sha: str
    head_sha: str
    ran_at: str
    stage: Literal["local", "ci"]
    results: tuple[GateResult, ...]
    coverage_pct: float | None
    passed: bool
    blocked_reasons: tuple[str, ...]


def finding_to_json(finding: Finding) -> dict[str, Any]:
    return {
        "rule": finding.rule,
        "path": finding.path,
        "line": finding.line,
        "message": finding.message,
    }


def result_to_json(result: GateResult) -> dict[str, Any]:
    return {
        "gate": result.gate,
        "status": result.status.value,
        "tool": result.tool,
        "tool_version": result.tool_version,
        "seconds": result.seconds,
        "findings": [finding_to_json(item) for item in result.findings],
        "detail": result.detail,
    }


def report_to_json(report: GateReport) -> dict[str, Any]:
    return {
        "schema_version": report.schema_version,
        "project": report.project,
        "story_id": report.story_id,
        "base_sha": report.base_sha,
        "head_sha": report.head_sha,
        "ran_at": report.ran_at,
        "stage": report.stage,
        "results": [result_to_json(item) for item in report.results],
        "coverage_pct": report.coverage_pct,
        "passed": report.passed,
        "blocked_reasons": list(report.blocked_reasons),
    }


def blocked_reason(result: GateResult) -> str:
    """One line for a red gate, naming the rules (or the error detail)."""
    rules = sorted({item.rule for item in result.findings})
    if rules:
        return f"{result.gate}: {', '.join(rules)}"
    detail = result.detail or result.status.value
    return f"{result.gate}: {result.status.value}: {detail}"
