"""Command line behind tools/gates/run_all.sh."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, cast

from grithstow.gates.environment import is_inside
from grithstow.gates.models import GateError, GateName, GateReport, report_to_json
from grithstow.gates.runner import FACTORY_PROJECT, GATES, run_gates

# A canonical report: the commit it certifies is its name (SHA-1 or SHA-256).
_CANONICAL = re.compile(r"([0-9a-f]{40}|[0-9a-f]{64})\.json")
REPORT_FOLDER = "gates"
INSIDE = "the report may not go into the checkout it describes"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_all.sh",
        description="Run the T0 gates on a worktree and write the JSON report.",
        allow_abbrev=False,
    )
    parser.add_argument("worktree", type=Path)
    parser.add_argument("--out", type=Path, help="report path (default: state dir)")
    parser.add_argument("--stage", choices=("local", "ci"), default="local")
    parser.add_argument(
        "--only", help="comma-separated gates; the report is partial and never passes"
    )
    parser.add_argument(
        "--base",
        help="base ref: start of the scanned history and of a product repo's changes",
    )
    parser.add_argument("--story", dest="story_id", help="story id (default: branch)")
    parser.add_argument(
        "--project",
        help=f"repository the worktree belongs to; {FACTORY_PROJECT} has exemptions "
        "(default: only the running factory's own folder is the factory)",
    )
    return parser


def _state_folder() -> Path | None:
    state = os.environ.get("GRITHSTOW_STATE", "")
    return Path(state) / REPORT_FOLDER if state else None


def canonical_commit(path: Path) -> str | None:
    """The commit whose canonical report `path` is, or None for any other path.

    `<sha>.json` is reserved in the state folder's `gates` folder and in every other
    folder of that name. The path counts as spelled and with links, `..` and short names
    resolved; letter case and what Windows drops or splits off a name (trailing dots and
    spaces, a stream after a colon) make no difference.
    """
    state = _state_folder()
    for spelled in (os.path.abspath(path), os.path.realpath(path)):
        candidate = Path(spelled)
        folder = candidate.parent
        reserved = folder.name.casefold().rstrip(". ") == REPORT_FOLDER or (
            state is not None
            and os.path.normcase(os.path.realpath(folder))
            == os.path.normcase(os.path.realpath(state))
        )
        name = candidate.name.split(":", 1)[0].rstrip(". ").casefold()
        match = _CANONICAL.fullmatch(name)
        if reserved and match:
            return match[1]
    return None


def refusal(path: Path, worktree: Path, head: str | None) -> str | None:
    """Why a run may not write its report here; None when it may.

    `head` is the commit a complete run certifies, None for a partial run.
    """
    if is_inside(path, worktree):
        return INSIDE
    if path.is_dir():
        return "the report path is a folder"
    commit = canonical_commit(path)
    if commit is not None and commit != head:
        return (
            "only a complete run for that commit may write a canonical report"
            if head is not None
            else "a run with --only may not write a canonical report"
        )
    return None


def write_report(report: GateReport, path: Path) -> None:
    """Replace the report in one step, so a reader never sees half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report_to_json(report), indent=2) + "\n"
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".report-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload.encode("utf-8"))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _stop(message: str) -> int:
    print(message)
    return 2


def _run(argv: Sequence[str] | None) -> int:
    args = build_parser().parse_args(argv)
    worktree = cast("Path", args.worktree).resolve()
    only_text = cast("str | None", args.only)
    out = cast("Path | None", args.out)
    partial = only_text is not None
    only: list[GateName] | None = None
    if only_text is not None:
        names = [item.strip() for item in only_text.split(",")]
        if not set(names) <= set(GATES):
            return _stop(f"--only names an unknown gate; known: {', '.join(GATES)}")
        only = cast("list[GateName]", names)
    state = _state_folder()
    if out is None and state is None:
        return _stop(
            "no --out and GRITHSTOW_STATE is not set; nowhere to write the report"
        )
    # What can be refused now is, before the gates cost any time.
    if is_inside(out or cast("Path", state), worktree):
        return _stop(INSIDE)
    if out is not None and partial:
        refused = refusal(out, worktree, None)
        if refused:
            return _stop(refused)
    project = cast("str | None", args.project)
    stage = cast("Literal['local', 'ci']", args.stage)
    if stage == "ci" and project and project.casefold().startswith("local/"):
        return _stop("Local projects support --stage local only.")
    pr_host = None
    if stage == "ci" and project and project.casefold() != FACTORY_PROJECT:
        from grithstow.prs.gh import GhPrHost
        from grithstow.prs.model import PrError

        try:
            pr_host = GhPrHost(project)
        except PrError:
            pr_host = None
    report = run_gates(
        worktree,
        only=only,
        stage=stage,
        base=cast("str | None", args.base),
        story_id=cast("str | None", args.story_id),
        project=project,
        pr_host=pr_host,
        caller_pythonpath=os.environ.get("GRITHSTOW_CALLER_PYTHONPATH", ""),
    )
    if out is not None:
        target = out
    else:
        name = (
            f"{report.head_sha}.partial.json" if partial else f"{report.head_sha}.json"
        )
        target = cast("Path", state) / name
    refused = refusal(target, worktree, None if partial else report.head_sha)
    if refused:
        return _stop(refused)
    write_report(report, target)
    for result in report.results:
        print(
            f"{result.gate}: {result.status.value} ({len(result.findings)} findings)"
            + (f" {result.detail}" if result.detail else "")
        )
    for reason in report.blocked_reasons:
        print(f"BLOCKED {reason}")
    if partial:
        print("partial run: this report is not a pass for the commit")
    print(f"report: {target}")
    green = bool(report.results) and all(item.is_green for item in report.results)
    return 0 if report.passed or (partial and green) else 1


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")  # a path in any alphabet
    try:
        return _run(argv)
    except GateError as exc:
        return _stop(f"cannot run the gates: {exc}")
    except Exception as exc:  # a traceback would quote what was being read
        return _stop(f"cannot run the gates: {type(exc).__name__}")


if __name__ == "__main__":
    sys.exit(main())
