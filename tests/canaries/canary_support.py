"""Helpers for the S0-8 canaries (tests/canaries/test_*.py). Not a test module.

A canary is a scratch story branch that goes through the normal path: the local gates run
on it (run_gates in process, real gitleaks, fake ruff, pyright and pytest), then the
StoryPrOpener of S0-7 is asked to publish it, on a LocalPrHost and a bare local remote.

Assumptions the tests make about the builder (the orchestrator logs them in DECISIONS.md):
K1. StoryPrOpener.publish is the one place that publishes. Given a report that did not
    pass it pushes nothing and raises PrError. When a PR for the branch already exists
    (an earlier green push) it also leaves that PR a draft and upserts one comment by
    marker that lists report.blocked_reasons, before it raises. If the builder puts this
    in another function, only `try_publish` below has to change.
K2. The canaries run as the product profile `linnake` (Worktree.project is "linnake"). The
    gates run under the gate name fpokrzywa/linnake, so the boundary gate is a real PASS.
    The factory case (boundary not_applicable) has its own tests in test_factory_publish.py.
K3. run_gates, the gate set and the other assumptions of tests/gates/s08_support.py (G1 to
    G8) hold; the license gate reads installed metadata from a folder put on sys.path.
K4. Nothing is printed of a secret, a license text or a file's content: a blocked comment
    holds rule names only.

Nothing here spells a denylisted term, a working secret or a non-commercial marker: each is
built at run time from parts.
"""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import sys
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from repo_support import FORBIDDEN_TERMS, REPO_ROOT, Repo, git, scrubbed_env
from s01_support import (
    FakeTools,
    commit_files,
    commit_green_project,
    make_fake_tools,
    set_green_specs,
)

from grithstow.gates.models import GateReport
from grithstow.gates.runner import run_gates
from grithstow.prs import LocalPrHost, PrError, PullRequest, StoryPrOpener
from grithstow.tickets import Risk, Size, Ticket
from grithstow.worktrees import Worktree
from grithstow.worktrees.config import gate_project_name

STORY = "S0-8"
BRANCH = "story/S0-8"
BASE_BRANCH = "main"
PRODUCT = "linnake"
TICKET_URL = "https://forge.invalid/fpokrzywa/grithstow_factory/blob/p/S0-8.yaml"
SENTINEL = "SENTINEL-FILE-CONTENT-S08"


def join(*parts: str) -> str:
    return "".join(parts)


def term() -> str:
    return FORBIDDEN_TERMS[0]


def secret_value() -> str:
    return join("gh", "p_") + secrets.token_hex(18)


def non_commercial_license() -> str:
    return join("CC-BY", "-NC-4.0")


# --- gitleaks, on its own ---------------------------------------------------------------


def gitleaks_detects(folder: Path, value: str) -> bool:
    """True when the real gitleaks (factory config) reports `value` in a scratch folder."""
    program = shutil.which("gitleaks")
    assert program is not None, "gitleaks is not on PATH: the canary cannot be proved"
    target = folder / "probe"
    target.mkdir(parents=True)
    (target / "settings.py").write_text(f'TOKEN = "{value}"\n', encoding="utf-8")
    report = folder / "probe-report.json"
    config = REPO_ROOT / "tools" / "gates" / "gitleaks" / "config.toml"
    proc = subprocess.run(
        [
            program,
            "dir",
            str(target),
            "--config",
            str(config),
            "--report-format",
            "json",
            "--report-path",
            str(report),
            "--no-banner",
            "--redact",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=scrubbed_env(),
        timeout=120,
        check=False,
    )
    if proc.returncode != 1 or not report.is_file():
        return False
    found = json.loads(report.read_text(encoding="utf-8"))
    return any(item.get("RuleID") == "github-pat" for item in found)


# --- the gates ---------------------------------------------------------------------------


def coverage_json(src_files: Sequence[str]) -> str:
    files: dict[str, object] = {}
    for path in src_files:
        files[path] = {
            "executed_lines": [],
            "missing_lines": [],
            "excluded_lines": [],
            "summary": {
                "covered_lines": 100,
                "num_statements": 100,
                "percent_covered": 100.0,
                "percent_covered_display": "100",
                "missing_lines": 0,
                "excluded_lines": 0,
            },
        }
    totals = {"percent_covered": 100.0, "covered_lines": 0, "num_statements": 0}
    return json.dumps({"meta": {"version": "7"}, "files": files, "totals": totals})


def green_tools(root: Path, src_files: Sequence[str]) -> FakeTools:
    tools = make_fake_tools(root)
    set_green_specs(tools)
    tools.set_spec(
        "pytest", "run", stdout="1 passed\n", coverage=coverage_json(src_files)
    )
    return tools


@contextmanager
def gate_environment(tools: FakeTools, site: Path) -> Generator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GRITHSTOW_PYTHON", str(tools.python))
        patch.delenv("GRITHSTOW_GITLEAKS", raising=False)
        patch.setattr(sys, "path", [str(site), *sys.path])
        yield


# --- the scratch repository, the host and the remote --------------------------------------


class PushSpy:
    """The worktree side of a push: sends story/<id> to the bare remote and counts it."""

    def __init__(self, remote: Path) -> None:
        self.remote = remote
        self.pushes = 0

    def push(self, wt: Worktree) -> None:
        self.pushes += 1
        git(
            wt.path,
            "push",
            "--quiet",
            self.remote.as_posix(),
            f"{wt.branch}:refs/heads/{wt.branch}",
        )

    def remote_sha(self, wt: Worktree) -> str | None:
        return refs(self.remote).get(f"refs/heads/{wt.branch}")


def refs(remote: Path) -> dict[str, str]:
    listing = git(remote, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    found: dict[str, str] = {}
    for line in listing.splitlines():
        if line:
            name, sha = line.split(" ", 1)
            found[name] = sha
    return found


def remote_objects(remote: Path) -> bytes:
    """The content of every object in the remote (what a clone could read)."""
    proc = subprocess.run(
        ["git", "-C", str(remote), "cat-file", "--batch-all-objects", "--batch"],
        capture_output=True,
        env=scrubbed_env(),
        timeout=120,
        check=True,
    )
    return proc.stdout


def remote_has(remote: Path, sha: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(remote), "cat-file", "-e", sha],
        capture_output=True,
        env=scrubbed_env(),
        timeout=60,
        check=False,
    )
    return proc.returncode == 0


def make_ticket() -> Ticket:
    return Ticket(
        id=STORY,
        phase="P1",
        epic="QA gate runner",
        story="As Freddie, I want every PR gated, so that nothing bad reaches review.",
        acceptance_criteria=(
            "Given a planted secret, when gated, then the PR is blocked with the reason",
        ),
        size=Size.L,
        points=5,
        depends_on=("S0-7",),
        touches=("src/grithstow/gates/",),
        risk=Risk.HIGH,
    )


@dataclass
class Scratch:
    repo: Repo
    remote: Path
    host: LocalPrHost
    pr_folder: Path
    spy: PushSpy
    opener: StoryPrOpener
    wt: Worktree
    base_sha: str

    def head(self) -> str:
        return self.repo.head()


def make_scratch(root: Path, project: str = PRODUCT) -> Scratch:
    """A product repository on `main` with a green project, a bare remote and no push."""
    remote = root / "remote.git"
    git(root, "init", "-q", "--bare", remote.as_posix())
    path = root / "worktree"
    path.mkdir()
    git(path, "init", "-q", "-b", BASE_BRANCH)
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    base_sha = commit_green_project(repo)
    git(path, "remote", "add", "origin", remote.as_posix())
    git(path, "checkout", "-q", "-b", BRANCH)
    pr_folder = root / "prs"
    pr_folder.mkdir()
    host = LocalPrHost(pr_folder)
    spy = PushSpy(remote)
    opener = StoryPrOpener(spy, host, ticket_url=TICKET_URL, remote_sha=spy.remote_sha)
    wt = Worktree(
        project=project,
        story_id=STORY,
        path=path,
        branch=BRANCH,
        base_ref=BASE_BRANCH,
        base_sha=base_sha,
        touches=("src/grithstow/gates/",),
    )
    return Scratch(repo, remote, host, pr_folder, spy, opener, wt, base_sha)


def commit_on_branch(scratch: Scratch, files: Mapping[str, str], message: str) -> str:
    return commit_files(scratch.repo, files, message)


def checkout_story(scratch: Scratch, sha: str) -> None:
    """Move story/S0-8 to `sha` (a clean tree, as the opener requires)."""
    git(scratch.repo.path, "checkout", "-q", "-B", BRANCH, sha)
    git(scratch.repo.path, "clean", "-q", "-f", "-d")


def run_local_gates(scratch: Scratch) -> GateReport:
    return run_gates(
        scratch.repo.path,
        base=scratch.base_sha,
        project=gate_project_name(scratch.wt.project),
        stage="local",
    )


def try_publish(scratch: Scratch, report: GateReport) -> PrError | PullRequest:
    try:
        return scratch.opener.publish(make_ticket(), scratch.wt, report)
    except PrError as refusal:
        return refusal


@dataclass(frozen=True)
class Snapshot:
    refs: dict[str, str]
    objects: bytes
    pushes: int
    pr: PullRequest | None
    comments: tuple[str, ...]
    stored: str  # everything the local PR host holds, as text


def snapshot(scratch: Scratch) -> Snapshot:
    pr = scratch.host.find(BRANCH)
    comments = scratch.host.comments(pr) if pr is not None else ()
    stored = "\n".join(
        item.read_text(encoding="utf-8", errors="replace")
        for item in sorted(scratch.pr_folder.iterdir())
        if item.is_file()
    )
    return Snapshot(
        refs=refs(scratch.remote),
        objects=remote_objects(scratch.remote),
        pushes=scratch.spy.pushes,
        pr=pr,
        comments=comments,
        stored=stored,
    )
