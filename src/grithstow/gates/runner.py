"""Assemble a GateReport (docs/contracts/gate-result.md) from the gate results."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from grithstow.gates.boundary import enabled, run_boundary
from grithstow.gates.checkout import Git, Workspace, changes_since, take_snapshot
from grithstow.gates.environment import Host, is_inside, remove_tree
from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import (
    SCHEMA_VERSION,
    Finding,
    GateError,
    GateName,
    GateReport,
    GateResult,
    GateStatus,
    blocked_reason,
)
from grithstow.gates.product_ci import run_product_ci
from grithstow.gates.scan import run_forbidden_source
from grithstow.gates.tools import run_lint, run_secrets, run_tests, run_types

if TYPE_CHECKING:
    from grithstow.prs.model import PrHost

_COMMON: tuple[GateName, ...] = (
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
)
GATES: tuple[GateName, ...] = (*_COMMON, "boundary", "product_ci")

# The only repository with exemptions. A tree is the factory when it is the running
# factory itself or when the caller says so, never because of a file in it.
FACTORY_PROJECT = "fpokrzywa/grithstow_factory"
# A ticket id (docs/contracts/ticket.md); any other branch name is not repeated.
_STORY_BRANCH = re.compile(r"story/([A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*-[0-9]+)")


def _error_result(
    gate: GateName, detail: str, findings: tuple[Finding, ...] = ()
) -> GateResult:
    return GateResult(
        gate=gate,
        status=GateStatus.ERROR,
        tool="grithstow",
        tool_version="",
        seconds=0.0,
        findings=findings,
        detail=detail,
    )


def _guarded(gate: GateName, work: Callable[[], GateResult]) -> GateResult:
    """An unexpected crash is an ERROR result, never a pass and never a skip."""
    try:
        return work()
    except GateError as exc:
        return _error_result(gate, str(exc), exc.findings)
    except Exception as exc:
        return _error_result(gate, f"crashed ({type(exc).__name__})")


def default_factory_root() -> Path:
    """The running factory: policy and config never come from the tree under test."""
    return Path(__file__).resolve().parents[3]


def is_factory(worktree: Path, factory_root: Path, project: str | None) -> bool:
    if project is not None:
        return project.casefold() == FACTORY_PROJECT
    try:
        return os.path.samefile(worktree, factory_root)
    except OSError:
        return False


def _project_name(project: str | None, *, factory: bool) -> str:
    if factory:
        return FACTORY_PROJECT
    return project if project is not None else "unidentified"


def current_story(git: Git, worktree: Path) -> str:
    branch = git.run(worktree, "branch", "--show-current")
    match = _STORY_BRANCH.fullmatch(branch.decode("utf-8", errors="replace").strip())
    return match[1] if match else ""


def _run_workspace_gates(
    workspace: Workspace,
    wanted: Sequence[GateName],
    root: Path,
    *,
    factory: bool,
    extra_metadata: str,
    project: str | None,
    pr_host: PrHost | None,
) -> tuple[dict[GateName, GateResult], float | None]:
    results: dict[GateName, GateResult] = {}
    coverage: float | None = None
    # Tests last: they run code of the tree, so nothing may be scanned after them.
    for gate in sorted(wanted, key=lambda name: name == "tests"):
        if gate == "lint":
            results[gate] = run_lint(workspace, root)
        elif gate == "types":
            results[gate] = run_types(workspace, root)
        elif gate == "secrets":
            results[gate] = run_secrets(workspace, root)
        elif gate == "licenses":
            results[gate] = _guarded(
                gate,
                lambda: run_licenses(
                    workspace.tree(),
                    root,
                    checkout=workspace.snapshot.root,
                    extra_metadata=extra_metadata,
                ),
            )
        elif gate == "forbidden_source":
            results[gate] = _guarded(
                gate, lambda: run_forbidden_source(workspace, root, factory=factory)
            )
        elif gate == "boundary":
            results[gate] = _guarded(
                gate,
                lambda: run_boundary(
                    workspace, applies=enabled(root, project, "boundary")
                ),
            )
        elif gate == "product_ci":
            results[gate] = _guarded(
                gate,
                lambda: run_product_ci(
                    pr_host,
                    workspace.snapshot.head,
                    has_ci=enabled(root, project, "product_ci"),
                ),
            )
        elif gate == "tests":
            results[gate], coverage = run_tests(workspace)
    return results, coverage


def _spoiled(result: GateResult, changes: tuple[Finding, ...]) -> GateResult:
    """The checkout changed during the run: no result of it counts."""
    return replace(
        result,
        status=GateStatus.ERROR,
        findings=result.findings + changes,
        detail="the checkout changed while the gates ran",
    )


def _run_all(
    git: Git,
    host: Host,
    worktree: Path,
    head: str,
    base_sha: str,
    wanted: Sequence[GateName],
    root: Path,
    work: Path,
    *,
    factory: bool,
    extra_metadata: str,
    project: str | None,
    pr_host: PrHost | None,
) -> tuple[dict[GateName, GateResult], float | None]:
    results: dict[GateName, GateResult] = {}
    try:
        snapshot = take_snapshot(git, worktree, head, work)
        if snapshot.is_tracked(Path(sys.prefix)):
            raise GateError("the checkout tracks files of the running environment")
    except GateError as exc:
        for gate in wanted:
            results[gate] = _error_result(gate, str(exc), exc.findings)
        return results, None
    workspace = Workspace(host, git, snapshot, base_sha, work)
    results, coverage = _run_workspace_gates(
        workspace,
        wanted,
        root,
        factory=factory,
        extra_metadata=extra_metadata,
        project=project,
        pr_host=pr_host,
    )
    try:
        changes = tuple(changes_since(git, snapshot))
    except GateError as exc:
        unreadable = Finding(
            rule="checkout.unreadable",
            path=None,
            line=None,
            message=f"cannot compare the checkout again: {exc}",
        )
        changes = exc.findings or (unreadable,)
    if changes:
        for gate, item in list(results.items()):
            results[gate] = _spoiled(item, changes)
    if workspace.sensitive_paths:
        for gate, item in results.items():
            findings = tuple(
                replace(finding, path=None)
                if finding.path in workspace.sensitive_paths
                else finding
                for finding in item.findings
            )
            results[gate] = replace(item, findings=findings)
    return results, coverage


def run_gates(
    worktree: Path,
    *,
    only: Sequence[GateName] | None = None,
    stage: Literal["local", "ci"] = "local",
    base: str | None = None,
    story_id: str | None = None,
    project: str | None = None,
    factory_root: Path | None = None,
    caller_pythonpath: str = "",
    pr_host: PrHost | None = None,
) -> GateReport:
    """Run the gates on HEAD of a checkout.

    With `only` the report is partial: it is never `passed`, whatever the results. The
    caller reads the results themselves (GateResult.is_green). `caller_pythonpath` is
    read for license metadata in a partial run only: what a full run certifies depends
    on the interpreter's own environment and nothing else.
    """
    root = factory_root or default_factory_root()
    factory = is_factory(worktree, root, project)
    name = _project_name(project, factory=factory)
    stage_gates: tuple[GateName, ...] = (
        (*_COMMON, "boundary") if stage == "local" else (*_COMMON, "product_ci")
    )
    if only is not None and (not only or not set(only) <= set(stage_gates)):
        raise GateError("the requested gates do not belong to this stage")
    wanted: list[GateName] = [
        gate for gate in stage_gates if only is None or gate in only
    ]
    if is_inside(Path(tempfile.gettempdir()), worktree):
        raise GateError("the temp folder is inside the checkout")
    work = Path(tempfile.mkdtemp(prefix="gsg-")).resolve()
    try:
        host = Host(worktree, work, root)
        git = Git(host)
        head = git.commit(worktree, "HEAD")
        base_sha = git.commit(worktree, base) if base else ""
        story = story_id if story_id is not None else current_story(git, worktree)
        found, coverage = _run_all(
            git,
            host,
            worktree,
            head,
            base_sha,
            wanted,
            root,
            work,
            factory=factory,
            extra_metadata=caller_pythonpath if only is not None else "",
            project=project,
            pr_host=pr_host,
        )
    finally:
        remove_tree(work)
    results = tuple(found[gate] for gate in wanted)
    red = [item for item in results if not item.is_green]
    complete = only is None and len(results) == len(stage_gates)
    return GateReport(
        schema_version=SCHEMA_VERSION,
        project=name,
        story_id=story,
        base_sha=base_sha,
        head_sha=head,
        ran_at=datetime.now(UTC).isoformat(timespec="seconds"),
        stage=stage,
        results=results,
        coverage_pct=coverage,
        passed=complete and not red,
        blocked_reasons=tuple(blocked_reason(item) for item in red),
    )
