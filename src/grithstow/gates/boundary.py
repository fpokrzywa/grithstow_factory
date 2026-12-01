"""Apply the project gate profile and check the product/factory boundary."""

from __future__ import annotations

import re
from pathlib import Path

from grithstow.gates.checkout import Workspace, printable_path
from grithstow.gates.models import Finding, GateError, GateResult, GateStatus
from grithstow.gates.scan import config_value, read_config

_FACTORY_FILES = re.compile(
    r"(?:AGENTS\.md|ORCHESTRATOR\.md|STATUS\.md|DECISIONS\.md|CLAUDE\.md|"
    r"RECOVERY-[^/]+\.md|"
    r"(?:src/grithstow|tools/gates|tools/hooks|tools/lanes|\.claude|\.codex|backlog|ledger)/.+|"
    r"config/(?:gates|licenses|denylist|factory|routing|spend)\.yaml)",
    re.IGNORECASE,
)
_WORKFLOW = re.compile(
    rb"tools[/\\]gates[/\\]|fpokrzywa/grithstow[_-]factory", re.IGNORECASE
)


def enabled(root: Path, project: str | None, gate: str) -> bool:
    if not project:
        raise GateError("the gate requires a project")
    policy = read_config(root, "gates.yaml")
    profiles = config_value(policy, "profiles")
    if not isinstance(profiles, dict):
        raise GateError("config/gates.yaml has no project profiles")
    profile = config_value(policy, "profiles", project)
    if profile is None:
        raise GateError("config/gates.yaml has no profile for the project")
    value = config_value(profile, gate)
    if not isinstance(value, bool):
        raise GateError("config/gates.yaml has an invalid project profile")
    return value


def run_boundary(workspace: Workspace, *, applies: bool) -> GateResult:
    findings: list[Finding] = []
    detail = ""
    if applies:
        base = workspace.base_files()
        for entry in workspace.snapshot.entries:
            path = entry.path
            if entry.sha == base.get(path):
                continue
            data = workspace.snapshot.blobs[entry.sha]
            if _FACTORY_FILES.fullmatch(path) or (
                path.casefold().startswith(".github/workflows/")
                and _WORKFLOW.search(data)
            ):
                findings.append(
                    Finding(
                        rule="boundary.factory_file",
                        path=printable_path(path),
                        line=None,
                        message="factory file or workflow in a product diff",
                    )
                )
        status = GateStatus.FAIL if findings else GateStatus.PASS
    else:
        status = GateStatus.NOT_APPLICABLE
        detail = "the factory profile allows factory files"
    return GateResult(
        gate="boundary",
        status=status,
        tool="grithstow",
        tool_version="",
        seconds=0.0,
        findings=tuple(findings),
        detail=detail,
    )
