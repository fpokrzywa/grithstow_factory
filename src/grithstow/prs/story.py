import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from grithstow.gates import GateReport, GateStatus
from grithstow.gates.boundary import enabled
from grithstow.gates.runner import default_factory_root
from grithstow.tickets import Ticket
from grithstow.worktrees import Worktree, WorktreeError
from grithstow.worktrees.config import gate_project_name
from grithstow.worktrees.process import executable

from .model import PrError, PrHost, PullRequest

SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_LOCAL_GATES = {
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
}
_FACTORY = "grithstow_factory"
_FACTORY_PATH = re.compile(
    r"fpokrzywa/grithstow_factory|AGENTS\.md|ORCHESTRATOR\.md|DECISIONS\.md|"
    r"STATUS\.md|RECOVERY-[\w.-]*|CLAUDE\.md|"
    r"(?:backlog/|docs/contracts|config/|ledger/|tools/|tests/prs|src/grithstow)"
    r"[\w./-]*|grithstow[\w.-]*",
    re.IGNORECASE,
)


class _Push(Protocol):
    def push(self, wt: Worktree) -> None: ...


def _git(path: Path, *args: str) -> bytes:
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "HOME",
            "USERPROFILE",
            "HOMEDRIVE",
            "HOMEPATH",
            "TEMP",
            "TMP",
            "TMPDIR",
        }
    }
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_ASKPASS="",
        SSH_ASKPASS="",
        SSH_ASKPASS_REQUIRE="never",
        GCM_INTERACTIVE="never",
        GIT_OPTIONAL_LOCKS="0",
        LC_ALL="C",
    )
    try:
        git = executable("git", path.resolve())
        result = subprocess.run(
            [
                git,
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.untrackedCache=false",
                *args,
            ],
            cwd=path,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (WorktreeError, OSError, ValueError, subprocess.TimeoutExpired):
        raise PrError("Could not inspect the worktree.") from None
    if result.returncode or result.stderr:
        raise PrError("Could not inspect the worktree.")
    return result.stdout


def worktree_head(wt: Worktree) -> str:
    if _git(wt.path, "symbolic-ref", "-q", "HEAD").strip() != (
        f"refs/heads/{wt.branch}".encode()
    ):
        raise PrError("The worktree is on the wrong branch.")
    head = (
        _git(wt.path, "rev-parse", "--verify", "HEAD")
        .strip()
        .decode("ascii", "replace")
    )
    if not SHA.fullmatch(head):
        raise PrError("The worktree has no valid head.")
    return head


def _clean_head(wt: Worktree) -> str:
    head = worktree_head(wt)
    config = _git(wt.path, "config", "--includes", "--null", "--list")
    if any(entry.lower().startswith(b"filter.") for entry in config.split(b"\0")):
        # Status can start a configured clean/process filter.
        raise PrError("The worktree has configured Git filters.")
    entries = _git(wt.path, "ls-files", "--stage", "-z")
    if any(entry.startswith(b"160000 ") for entry in entries.split(b"\0")):
        raise PrError("The worktree contains a submodule.")
    flags = _git(wt.path, "ls-files", "-v", "-z")
    if any(entry[:1] == b"S" or entry[:1].islower() for entry in flags.split(b"\0")):
        raise PrError("The worktree has files hidden from Git status.")
    if _git(
        wt.path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignore-submodules=none",
    ):
        raise PrError("The worktree contains uncommitted changes.")
    if worktree_head(wt) != head:
        raise PrError("The branch head changed during inspection.")
    return head


def _ticket_text(text: str, *, factory: bool) -> str:
    text = " ".join(text.split())
    if not factory:
        text = _FACTORY_PATH.sub("[internal path]", text)
    text = re.sub(r"\b(APPROVE|CHANGES)\b", lambda match: match[0].lower(), text)
    text = re.sub(r"\[[xX]\]", "[ ]", text)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"([\\`*_[\]{}()!|#~])", r"\\\1", text)
    return text.replace("@", "@\u200b").replace(":", "&#58;")


class StoryPrOpener:
    def __init__(
        self,
        worktrees: _Push,
        host: PrHost,
        *,
        ticket_url: str,
        remote_sha: Callable[[Worktree], str | None],
    ) -> None:
        self._worktrees = worktrees
        self._host = host
        self._ticket_url = ticket_url
        self._remote_sha = remote_sha

    def publish(self, ticket: Ticket, wt: Worktree, gates: GateReport) -> PullRequest:
        factory = wt.project == _FACTORY
        project = gate_project_name(wt.project)
        if (
            not re.fullmatch(r"[A-Z][A-Z0-9]*-[0-9]+", ticket.id)
            or wt.branch != f"story/{ticket.id}"
            or not wt.base_ref
            or wt.base_ref.startswith("-")
            or wt.story_id != ticket.id
            or gates.story_id != ticket.id
            or gates.project != project
            or gates.schema_version != 1
            or gates.stage != "local"
            or gates.base_sha != wt.base_sha
            or len(gates.results) != len(_LOCAL_GATES)
            or {result.gate for result in gates.results} != _LOCAL_GATES
        ):
            raise PrError("Publishing requires a complete local report for this story.")
        if _clean_head(wt) != gates.head_sha:
            raise PrError("The report does not certify the branch head.")
        if not gates.passed or gates.blocked_reasons:
            if not gates.passed and gates.blocked_reasons:
                pr = self._host.find(wt.branch)
                if (
                    pr is not None
                    and pr.draft
                    and pr.state == "open"
                    and pr.head_branch == wt.branch
                    and pr.base_branch == wt.base_ref
                ):
                    self._host.comment(
                        pr, "grithstow:blocked", "\n".join(gates.blocked_reasons)
                    )
            raise PrError("Publishing requires passing local gates.")
        try:
            boundary_applies = enabled(default_factory_root(), project, "boundary")
        except Exception:
            raise PrError("Could not read the boundary profile.") from None
        for result in gates.results:
            expected = GateStatus.PASS
            if (
                result.gate == "boundary"
                and not boundary_applies
                and result.status == GateStatus.NOT_APPLICABLE
            ):
                expected = GateStatus.NOT_APPLICABLE
            if result.findings or result.status != expected:
                raise PrError("Publishing requires passing local gates.")

        lines = [ticket.id]
        if factory:
            lines.append(self._ticket_url)
        lines.extend(
            [
                f"Risk: {ticket.risk.value if ticket.risk else 'not planned'}",
                "",
                _ticket_text(ticket.story, factory=factory),
                "",
                "## Acceptance criteria",
                "",
            ]
        )
        lines.extend(
            f"- [ ] {_ticket_text(item, factory=factory)}"
            for item in ticket.acceptance_criteria
        )
        lines.extend(["", "## QA report", ""])
        lines.extend(
            f"- {result.gate}: {result.status.value}" for result in gates.results
        )
        body = "\n".join(lines) + "\n"

        pr = self._host.find(wt.branch)
        if pr is not None and (
            pr.head_branch != wt.branch
            or pr.base_branch != wt.base_ref
            or pr.state != "open"
            or not pr.draft
        ):
            raise PrError(
                "The existing PR is not an open draft for this story and base."
            )
        try:
            if self._remote_sha(wt) != gates.head_sha:
                if _clean_head(wt) != gates.head_sha:
                    raise PrError("The worktree changed before the push.")
                self._worktrees.push(wt)
        except WorktreeError:
            raise PrError("Could not push the story branch.") from None
        if pr is None:
            title = f"{ticket.id}: {_ticket_text(ticket.epic, factory=factory)}"
            opened = self._host.open_draft(wt, title, body)
            if (
                opened.head_sha != gates.head_sha
                or opened.head_branch != wt.branch
                or opened.base_branch != wt.base_ref
                or opened.state != "open"
                or not opened.draft
            ):
                raise PrError("The opened PR does not match the certified draft.")
            return opened
        updated = replace(pr, head_sha=gates.head_sha)
        self._host.update(updated, body=body)
        return updated
