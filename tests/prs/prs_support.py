"""Helpers for the S0-7 PR opener tests (tests/prs/test_pr_*.py). Not a test module.

Nothing here writes outside the tmp_path a test is given. Git runs with an isolated
global and system config (conftest.py). No test starts the real gh: GhPrHost is always
given the launcher that make_fake_gh writes, which runs fake_gh_script.py.

Assumptions the tests make about the builder (the orchestrator logs these in DECISIONS.md):
A1. grithstow.prs exports PullRequest, PrHost, PrOpener, PrError, LocalPrHost, GhPrHost
    and StoryPrOpener with the signatures of the brief: LocalPrHost(folder) (the folder
    is a scratch folder, created by the test); GhPrHost(repo, *, program=None,
    timeout_s=...); StoryPrOpener(worktrees, host, *, ticket_url, remote_sha) with
    publish(ticket, wt, gates) -> PullRequest.
A2. PrError (an Exception) is raised for every refusal and for every failed, slow or
    unparsable gh call. A refusal pushes nothing and opens nothing.
A3. remote_sha is a callable (Worktree) -> str | None: the sha the remote holds for
    wt.branch, None when the branch is absent. publish pushes through worktrees.push(wt)
    only when that sha is not the branch head, so a resumed publish does not push again.
A4. The expected gate stage is "local" (gates run before the first push). The report
    holds one result for each gate in LOCAL_GATES: the six S0-1 gates plus boundary.
A5. The factory project is "grithstow_factory" (config/factory.yaml); a gate report names it as
    fpokrzywa/grithstow_factory. Any other worktree.project is a product repository: its body carries
    the ticket text and never ticket_url.
A6. A host that refuses drafts makes GhPrHost open a normal PR titled "[draft] ...". The
    PullRequest it returns has draft True, and so does find() of that PR (its title
    carries the prefix).
A7. GhPrHost calls gh only as: pr list --repo R --head B --state all --json F; pr create
    --repo R [--draft] --base BASE --head B --title T --body-file FILE (prints the PR
    URL); pr view URL --repo R --json F; pr edit URL --repo R --body-file FILE;
    api --method POST|PATCH PATH --input - (JSON body on stdin); api PATH for the comment
    list and check-runs. F is a comma list that includes number, url, headRefName,
    headRefOid, isDraft and state. Bodies never appear in argv.
A8. ci(sha) reads repos/R/commits/SHA/check-runs. LocalPrHost has no CI: the ci tests
    run through GhPrHost only.
A9. A PR URL is https://<host>/<owner>/<repo>/pull/<number>, and the repository is the
    part before /pull/. A PR of another repository is a PrError.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from grithstow.gates import GateName, GateReport, GateResult, GateStatus
from grithstow.prs import LocalPrHost, PrHost, PullRequest, StoryPrOpener
from grithstow.tickets import Risk, Size, Ticket
from grithstow.worktrees import Worktree

STORY = "S0-7"
BRANCH = "story/S0-7"
BASE_REF = "phase/p1"
PRODUCT = "linnake"
PRODUCT_REPORT = "fpokrzywa/linnake"
FACTORY = "grithstow_factory"  # worktree.project, as in config/factory.yaml (S0-4)
FACTORY_REPORT = "fpokrzywa/grithstow_factory"  # --project of the gate run
REPO = "example-owner/linnake-app"
TICKET_URL = (
    "https://forge.invalid/fpokrzywa/grithstow_factory/blob/phase/p1/"
    "backlog/tickets/S0-7.yaml"
)
STORY_TEXT = (
    "As Freddie, I want each story to open a draft PR with the ticket and a QA "
    "report stub, so that every change arrives the same way."
)
CRITERIA: tuple[str, ...] = (
    "Given a finished build, when pushed, then one PR exists that links the ticket",
    "Publishing again updates the same PR and never opens a second one",
    "The PR body carries a QA report stub with every gate and its status",
)
LOCAL_GATES: tuple[GateName, ...] = (
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
)
GATE_TOOLS: dict[GateName, tuple[str, str]] = {
    "lint": ("ruff", "0.12.0"),
    "types": ("pyright", "1.1.400"),
    "tests": ("pytest", "8.4.2"),
    "secrets": ("gitleaks", "8.30.1"),
    "licenses": ("license-check", "1.0.0"),
    "forbidden_source": ("forbidden-source-scan", "1.0.0"),
    "boundary": ("boundary-check", "1.0.0"),
}
# Names that belong to the factory repository. A product PR body must hold none of them.
FACTORY_MARKERS: tuple[str, ...] = (
    "AGENTS.md",
    "ORCHESTRATOR.md",
    "DECISIONS.md",
    "STATUS.md",
    "RECOVERY-",
    "CLAUDE.md",
    "backlog/",
    "docs/contracts",
    "config/",
    "ledger/",
    "tools/",
    "tests/prs",
    "src/grithstow",
    "grithstow",
    FACTORY_REPORT,
)
FAKE_GH_SCRIPT = Path(__file__).with_name("fake_gh_script.py")
GIT_KEEP = frozenset(
    {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT"}
)

UNCHECKED_PREFIX = "- [ ] "
CHECKED = re.compile(r"^\s*[-*]\s*\[[xX]\]")
MENTION = re.compile(r"(?<![\w\\`])@[A-Za-z0-9][A-Za-z0-9-]*")


# ----------------------------------------------------------------------------- git


def _git_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_") or key in GIT_KEEP
    }


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-c",
            "user.name=s0-7 fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_git_env(),
        timeout=120,
        check=False,
    )


def git(cwd: Path, *args: str) -> str:
    proc = run_git(cwd, *args)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def commit_file(repo: Path, rel: str, text: str, message: str) -> str:
    write(repo / rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@dataclass(frozen=True, slots=True)
class StoryRepos:
    remote: Path  # bare repository, empty at the start of each test
    worktree: Path  # a clone with phase/p1 at base_sha and story/S0-7 checked out
    base_sha: str

    def head(self) -> str:
        return git(self.worktree, "rev-parse", "HEAD")


def make_story_repos(root: Path) -> StoryRepos:
    remote = root / "remote.git"
    git(root, "init", "-q", "--bare", remote.as_posix())
    worktree = root / "S0-7"
    worktree.mkdir()
    git(worktree, "init", "-q", "-b", BASE_REF)
    write(worktree / "README.md", "base\n")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "base")
    base_sha = git(worktree, "rev-parse", "HEAD")
    git(worktree, "checkout", "-q", "-b", BRANCH)
    git(worktree, "remote", "add", "origin", remote.as_posix())
    commit_file(worktree, "src/grithstow/prs/story.py", "VALUE = 1\n", "S0-7: change")
    return StoryRepos(remote=remote, worktree=worktree, base_sha=base_sha)


# --------------------------------------------------------------------- domain values


def make_ticket(criteria: tuple[str, ...] = CRITERIA) -> Ticket:
    return Ticket(
        id=STORY,
        phase="P1",
        epic="PR opener",
        story=STORY_TEXT,
        acceptance_criteria=criteria,
        size=Size.S,
        points=2,
        depends_on=("S0-4",),
        touches=("src/grithstow/prs/", "tests/prs/"),
        risk=Risk.MEDIUM,
    )


def make_worktree(repos: StoryRepos, project: str = FACTORY) -> Worktree:
    return Worktree(
        project=project,
        story_id=STORY,
        path=repos.worktree,
        branch=BRANCH,
        base_ref=BASE_REF,
        base_sha=repos.base_sha,
        touches=("src/grithstow/prs/", "tests/prs/"),
    )


def worktree_for(path: Path, base_sha: str = "0" * 40) -> Worktree:
    return Worktree(
        project=FACTORY,
        story_id=STORY,
        path=path,
        branch=BRANCH,
        base_ref=BASE_REF,
        base_sha=base_sha,
        touches=(),
    )


def gate_results(
    *,
    failing: GateName | None = None,
    gates: Sequence[GateName] = LOCAL_GATES,
) -> tuple[GateResult, ...]:
    results: list[GateResult] = []
    for gate in gates:
        tool, version = GATE_TOOLS[gate]
        status = GateStatus.FAIL if gate == failing else GateStatus.PASS
        results.append(
            GateResult(
                gate=gate,
                status=status,
                tool=tool,
                tool_version=version,
                seconds=0.5,
            )
        )
    return tuple(results)


def make_report(
    *,
    head_sha: str,
    base_sha: str,
    project: str = FACTORY_REPORT,
    story_id: str = STORY,
    stage: Literal["local", "ci"] = "local",
    results: tuple[GateResult, ...] | None = None,
    passed: bool = True,
    blocked: tuple[str, ...] = (),
    ran_at: str = "2026-11-25T10:00:00Z",
) -> GateReport:
    return GateReport(
        schema_version=1,
        project=project,
        story_id=story_id,
        base_sha=base_sha,
        head_sha=head_sha,
        ran_at=ran_at,
        stage=stage,
        results=gate_results() if results is None else results,
        coverage_pct=100.0,
        passed=passed,
        blocked_reasons=blocked,
    )


# ------------------------------------------------------------------- body checks


def unchecked_lines(body: str) -> list[str]:
    return [line for line in body.splitlines() if line.startswith(UNCHECKED_PREFIX)]


def checked_lines(body: str) -> list[str]:
    return [line for line in body.splitlines() if CHECKED.match(line)]


def gate_line_has(body: str, gate: str, status: str) -> bool:
    return any(gate in line and status in line for line in body.splitlines())


def live_mentions(body: str) -> list[str]:
    """@names that GitHub would notify: not in a code span, not escaped, not split."""
    outside_code = re.sub(r"`[^`]*`", "", body)
    return MENTION.findall(outside_code)


# ---------------------------------------------------------------- host doubles


class PushSpy:
    """The worktree side of a push: sends story/<id> to the bare remote and counts it."""

    def __init__(self, remote: Path) -> None:
        self.remote = remote
        self.pushes: list[str] = []

    def push(self, wt: Worktree) -> None:
        self.pushes.append(wt.branch)
        git(
            wt.path,
            "push",
            "--quiet",
            self.remote.as_posix(),
            f"{wt.branch}:refs/heads/{wt.branch}",
        )

    def remote_sha(self, wt: Worktree) -> str | None:
        proc = run_git(
            self.remote, "rev-parse", "--verify", "--quiet", f"refs/heads/{wt.branch}"
        )
        return proc.stdout.strip() if proc.returncode == 0 else None


class RecordingHost:
    """Wraps a PrHost, counts what publish asked for, and fails a call once on request."""

    def __init__(self, inner: PrHost) -> None:
        self.inner = inner
        self.open_calls = 0
        self.opened: list[PullRequest] = []
        self.titles: list[str] = []
        self.bodies: list[str] = []  # bodies sent to open_draft and update, in order
        self.updates = 0
        self.fail_next_open: BaseException | None = None
        self.fail_next_update: BaseException | None = None

    def find(self, head_branch: str) -> PullRequest | None:
        return self.inner.find(head_branch)

    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest:
        self.open_calls += 1
        if self.fail_next_open is not None:
            failure, self.fail_next_open = self.fail_next_open, None
            raise failure
        pr = self.inner.open_draft(wt, title, body)
        self.opened.append(pr)
        self.titles.append(title)
        self.bodies.append(body)
        return pr

    def update(self, pr: PullRequest, *, body: str) -> None:
        if self.fail_next_update is not None:
            failure, self.fail_next_update = self.fail_next_update, None
            raise failure
        self.inner.update(pr, body=body)
        self.updates += 1
        self.bodies.append(body)

    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        self.inner.comment(pr, marker, body)

    def comments(self, pr: PullRequest) -> tuple[str, ...]:
        return self.inner.comments(pr)

    def ci(self, sha: str) -> Literal["none", "pending", "success", "failure"]:
        return self.inner.ci(sha)


@dataclass
class Harness:
    story: StoryRepos
    spy: PushSpy
    host: RecordingHost
    worktree: Worktree

    def opener(self) -> StoryPrOpener:
        return StoryPrOpener(
            self.spy,
            self.host,
            ticket_url=TICKET_URL,
            remote_sha=self.spy.remote_sha,
        )

    def green(self, criteria: tuple[str, ...] = CRITERIA) -> tuple[Ticket, GateReport]:
        return make_ticket(criteria), make_report(
            head_sha=self.story.head(), base_sha=self.story.base_sha
        )


def make_harness(root: Path, project: str = FACTORY) -> Harness:
    story = make_story_repos(root)
    (root / "prs").mkdir()
    return Harness(
        story=story,
        spy=PushSpy(story.remote),
        host=RecordingHost(LocalPrHost(root / "prs")),
        worktree=make_worktree(story, project),
    )


# ----------------------------------------------------------------- fake gh


@dataclass
class FakeGh:
    launcher: Path
    state_path: Path
    log_path: Path

    def state(self) -> dict[str, Any]:
        return cast(
            dict[str, Any], json.loads(self.state_path.read_text(encoding="utf-8"))
        )

    def calls(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        lines = self.log_path.read_text(encoding="utf-8").splitlines()
        return [cast(dict[str, Any], json.loads(line)) for line in lines if line]

    def argv_list(self) -> list[list[str]]:
        return [cast(list[str], call["argv"]) for call in self.calls()]

    def count(self, subcommand: str) -> int:
        return sum(1 for argv in self.argv_list() if " ".join(argv[:2]) == subcommand)

    def created_prs(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.state()["prs"])


def make_fake_gh(
    root: Path, *, heads: dict[str, str] | None = None, **knobs: Any
) -> FakeGh:
    folder = root / "fake-gh"
    folder.mkdir(parents=True)
    state_path = folder / "state.json"
    log_path = folder / "calls.jsonl"
    state: dict[str, Any] = {
        "prs": [],
        "heads": dict(heads or {}),
        "comments": {},
        "next_comment_id": 100,
        "check_runs": {},
        **knobs,
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")
    python = str(getattr(sys, "_base_executable", sys.executable))
    script = str(FAKE_GH_SCRIPT)
    if os.name == "nt":
        launcher = folder / "gh.cmd"
        text = (
            f'@echo off\r\n"{python}" -I "{script}" "{state_path}" "{log_path}" %*\r\n'
        )
    else:
        launcher = folder / "gh"
        text = f'#!/bin/sh\nexec "{python}" -I "{script}" "{state_path}" "{log_path}" "$@"\n'
    launcher.write_bytes(text.encode("utf-8"))
    if os.name != "nt":
        launcher.chmod(0o755)
    return FakeGh(launcher=launcher, state_path=state_path, log_path=log_path)


def pr_entry(
    number: int, *, branch: str = BRANCH, repo: str = REPO, draft: bool = False
) -> dict[str, Any]:
    return {
        "number": number,
        "repo": repo,
        "title": f"{STORY}: PR opener",
        "headRefName": branch,
        "baseRefName": BASE_REF,
        "isDraft": draft,
        "state": "OPEN",
        "body": "",
    }


def with_file_placeholder(argv: list[str]) -> list[str]:
    """argv with the value after --body-file replaced, so the temp file name is not pinned."""
    index = argv.index("--body-file") + 1
    return [("<FILE>" if i == index else arg) for i, arg in enumerate(argv)]


def check_run(status: str, conclusion: str | None) -> dict[str, Any]:
    return {"name": "ci", "status": status, "conclusion": conclusion}
