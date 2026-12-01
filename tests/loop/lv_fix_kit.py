"""Support for the LV-fix tests in tests/loop (test_lv_fix_*.py). Nothing here is a test.

Every test builds its own product repository (a git repo with a bare remote and base
`main`), factory root, work root, state dir and fakes under pytest's tmp_path. No test
starts a real claude, codex, gh or gitleaks, and none uses the network.

Interface assumed here (the orchestrator logs these in DECISIONS.md):
K1. grithstow.__main__ keeps the names the live run found: main(), _run(root, project,
    tickets_path, state, stop, plan, phase, *, local=False), and the module globals
    GitWorktrees, ClaudeRunner, CrossVendorReviewer, RunLoop, run_gates, _GitHubHost and
    _ReviewHost. The tests replace those globals with fakes. grithstow.agents.CodexRunner
    is replaced the same way.
K2. The gates the loop runs reach grithstow.__main__.run_gates as
    run_gates(worktree, base=..., story_id=..., stage=..., project=<gate project name>,
    factory_root=...), the call that exists today. A test replaces run_gates and reads
    `project`.
K3. StoryPrOpener.publish reads the boundary profile through
    grithstow.prs.story.default_factory_root(); a test points that at a scratch factory
    root whose config/gates.yaml has the profiles of the scratch projects.
K4. The gate project name of a project key: fpokrzywa/grithstow_factory,
    fpokrzywa/linnake, and local/<key> for a key not in PROJECT_REMOTES with no
    github_repo. Tests read it only through the behavior above, never through a helper
    name.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

import pytest
import yaml
from loop_kit import (
    LOCAL_GATES,
    REPO_ROOT,
    ROUTING_PATH,
    Blocking,
    CriterionCheck,
    Verdict,
    git,
    make_ticket,
    other_vendor,
    ticket_spec,
    tier_models,
    write_text,
)

from grithstow.agents import (
    AgentRunner,
    AgentSpec,
    ClaudeRunner,
    CodexRunner,
    RunResult,
    RunStatus,
    Vendor,
)
from grithstow.gates import GateReport, GateResult, GateStatus
from grithstow.jobs import FileJobStore, JobRecord, State
from grithstow.ledger import Ledger
from grithstow.loop import RunLoop
from grithstow.prs import LocalPrHost
from grithstow.tickets import Ticket
from grithstow.worktrees import GitWorktrees, Worktree

PRODUCT = "scratchprod"
BASE = "main"
FACTORY_KEY = "grithstow_factory"
FACTORY_GATE = "fpokrzywa/grithstow_factory"
LINNAKE_GATE = "fpokrzywa/linnake"
FAKE_CLAUDE: Path = REPO_ROOT / "tests" / "agents" / "fake_claude.py"
TOUCHES: tuple[str, ...] = ("src/dummy/", "tests/dummy/")
SECRET_SHAPED_TOKEN = "sk-" + "ant-api03-" + "Zq9" * 10 + "AA"

TICKET_YAML = """\
id: DUM-1
phase: P1
epic: Scratch
story: As a tester, I want a dummy story.
acceptance_criteria:
- Given nothing, when run, then something
size: XS
points: 1
depends_on: []
touches:
- src/dummy/
- tests/dummy/
risk: LOW
private: false
role_hint: builder
maturity: L1
"""


def isolate_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "gitconfig-global"
    config.write_bytes(b"")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("GRITHSTOW_WORK", raising=False)
    monkeypatch.delenv("GRITHSTOW_STATE", raising=False)
    monkeypatch.setenv("HOME", home.as_posix())
    monkeypatch.setenv("USERPROFILE", home.as_posix())
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", config.as_posix())
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


def no_sync(path: Path) -> None:
    return None


class QuietWorktrees(GitWorktrees):
    """GitWorktrees without the offline `uv sync` (a scratch product has no lock file)."""

    def __init__(
        self, repo: Path, *, project: str, work_root: Path, base_ref: str
    ) -> None:
        super().__init__(
            repo,
            project=project,
            work_root=work_root,
            base_ref=base_ref,
            sync=no_sync,
            temp_roots=(),
        )


# ------------------------------------------------------------------ product repo


@dataclass(frozen=True)
class Product:
    root: Path
    repo: Path
    remote: Path
    work_root: Path
    state_dir: Path
    prs_dir: Path

    def worktrees(self, project: str = PRODUCT) -> GitWorktrees:
        return QuietWorktrees(
            self.repo, project=project, work_root=self.work_root, base_ref=BASE
        )


def make_product(root: Path) -> Product:
    root.mkdir(parents=True, exist_ok=True)
    for folder in (root, *root.parents):
        if (folder / ".git").exists():
            raise AssertionError(f"{root} is inside the git checkout {folder}")
    remote = root / "remote.git"
    git(root, "init", "-q", "--bare", remote.as_posix())
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", BASE)
    git(repo, "config", "user.name", "LV Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "core.autocrlf", "false")
    write_text(repo / "README.md", "scratch product\n")
    write_text(repo / "src" / "dummy" / "__init__.py", "")
    write_text(repo / ".gitignore", ".venv/\n.tmp/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "remote", "add", "origin", remote.as_posix())
    git(repo, "push", "-q", "origin", f"{BASE}:refs/heads/{BASE}")
    work = root / "work"
    state = root / "state"
    prs = root / "prs"
    for folder in (work, state, prs):
        folder.mkdir()
    return Product(root, repo, remote, work, state, prs)


def write_ticket_folder(root: Path) -> Path:
    folder = root / "tickets"
    write_text(folder / "DUM-1.yaml", TICKET_YAML)
    return folder


def job_history(
    product: Product, story: str, project: str = PRODUCT
) -> tuple[JobRecord, ...]:
    with FileJobStore(product.state_dir, project) as store:
        return store.history(story)


def blocked_records(
    product: Product, story: str, project: str = PRODUCT
) -> list[JobRecord]:
    """The records that move the job into BLOCKED (a note on a blocked job is no entry)."""
    history = job_history(product, story, project)
    return [
        record
        for index, record in enumerate(history)
        if record.state is State.BLOCKED
        and (index == 0 or history[index - 1].state is not State.BLOCKED)
    ]


# ---------------------------------------------------------------- factory root


def make_factory_root(
    root: Path, projects: Mapping[str, tuple[Path, str | None]], work_root: Path
) -> Path:
    """A scratch factory root: the real config, its own factory.yaml and gates.yaml.

    gates.yaml has an explicit profile per gate project name and no bare `linnake`
    entry and no default profile.
    """
    factory = root / "factory"
    shutil.copytree(REPO_ROOT / "config", factory / "config")
    (factory / "ledger").mkdir()
    lines = [f"work_root: {work_root.as_posix()}", "projects:"]
    profiles: dict[str, dict[str, bool]] = {
        FACTORY_GATE: {"boundary": False, "product_ci": False},
        LINNAKE_GATE: {"boundary": True, "product_ci": True},
    }
    for key, (repo, github) in projects.items():
        lines.extend(
            [f"  {key}:", f"    repo: {repo.as_posix()}", f"    base_ref: {BASE}"]
        )
        if github is not None:
            lines.append(f"    github_repo: {github}")
        else:
            profiles[f"local/{key}"] = {"boundary": False, "product_ci": False}
    write_text(factory / "config" / "factory.yaml", "\n".join(lines) + "\n")
    original: object = yaml.safe_load(
        (REPO_ROOT / "config" / "gates.yaml").read_text(encoding="utf-8")
    )
    assert isinstance(original, dict)
    policy = {**cast("dict[str, Any]", original), "profiles": profiles}
    write_text(
        factory / "config" / "gates.yaml",
        yaml.safe_dump(policy, sort_keys=False),
    )
    return factory


# ----------------------------------------------------------------- fake agents


def agent_result(
    agent: AgentSpec,
    worktree: Worktree,
    transcripts: Path,
    *,
    status: RunStatus = RunStatus.OK,
    commits: tuple[str, ...] = (),
    changed: tuple[str, ...] = (),
    violations: tuple[str, ...] = (),
) -> RunResult:
    head = git(worktree.path, "rev-parse", "HEAD")
    transcript = transcripts / (
        f"{worktree.story_id}-{agent.role}-{agent.attempt}-{time.monotonic_ns()}.jsonl"
    )
    write_text(transcript, '{"fake": true}\n')
    return RunResult(
        schema_version=1,
        status=status,
        spec=agent,
        story_id=worktree.story_id,
        base_sha=worktree.base_sha,
        head_sha=head,
        commits=commits,
        changed_paths=changed,
        violations=violations,
        final_message="done",
        transcript=transcript,
        transcript_sha256=hashlib.sha256(transcript.read_bytes()).hexdigest(),
        exit_code=0 if status is RunStatus.OK else 1,
        started_at="2026-11-25T10:00:00Z",
        minutes=0.0,
        tokens_in=None,
        tokens_out=None,
        error=None if status is RunStatus.OK else "failed",
    )


def commit_change(
    worktrees: GitWorktrees, worktree: Worktree, agent: AgentSpec
) -> tuple[str, str]:
    """What an adapter does on success: edit inside touches, the host commits."""
    slug = worktree.story_id.lower().replace("-", "_")
    rel = (
        f"tests/dummy/test_{slug}.py"
        if agent.role == "test_writer"
        else f"src/dummy/{slug}.py"
    )
    count = int(git(worktree.path, "rev-list", "--count", f"{worktree.base_sha}..HEAD"))
    write_text(worktree.path / rel, f"VALUE = {count}\n")
    message = (
        f"{worktree.story_id}: {agent.role} attempt {agent.attempt}\n\n"
        f"Story: {worktree.story_id}\nBuilt-By: {agent.vendor.value}/{agent.model}\n"
        f"Attempt: {agent.attempt}\n"
    )
    return worktrees.commit(worktree, message, (rel,)), rel


@dataclass
class AgentLog:
    transcripts: Path
    runs: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])

    def vendors_for(self, role: str) -> set[str]:
        return {vendor for vendor, kind, _story in self.runs if kind == role}


class CommittingAgent:
    """An AgentRunner whose every run edits inside touches and is committed."""

    def __init__(self, vendor: Vendor, worktrees: GitWorktrees, log: AgentLog) -> None:
        self.vendor = vendor
        self.worktrees = worktrees
        self.log = log

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        self.log.runs.append((agent.vendor.value, agent.role, worktree.story_id))
        sha, rel = commit_change(self.worktrees, worktree, agent)
        return agent_result(
            agent, worktree, self.log.transcripts, commits=(sha,), changed=(rel,)
        )


type AgentFactory = Callable[..., CommittingAgent]


def agent_factory(vendor: Vendor, log: AgentLog) -> AgentFactory:
    def build(
        worktrees: GitWorktrees,
        *,
        state_dir: Path,
        forbidden_roots: Sequence[Path],
        job_store: FileJobStore,
    ) -> CommittingAgent:
        return CommittingAgent(vendor, worktrees, log)

    return build


class SelfBlockingRunner:
    """Blocks the job itself, as runner.py does, then returns POLICY_VIOLATION."""

    def __init__(
        self,
        worktrees: GitWorktrees,
        jobs: FileJobStore,
        log: AgentLog,
        violating_role: str,
        reason: str,
    ) -> None:
        self.worktrees = worktrees
        self.jobs = jobs
        self.log = log
        self.violating_role = violating_role
        self.reason = reason

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        self.log.runs.append((agent.vendor.value, agent.role, worktree.story_id))
        if agent.role != self.violating_role:
            sha, rel = commit_change(self.worktrees, worktree, agent)
            return agent_result(
                agent, worktree, self.log.transcripts, commits=(sha,), changed=(rel,)
            )
        self.jobs.advance(worktree.story_id, State.BLOCKED, reason=self.reason)
        return agent_result(
            agent,
            worktree,
            self.log.transcripts,
            status=RunStatus.POLICY_VIOLATION,
            violations=(self.reason,),
        )


# ------------------------------------------------------------ gates and reviewer


def passing_report(
    project: str, story_id: str, base_sha: str, head_sha: str, stage: str
) -> GateReport:
    results = tuple(
        GateResult(
            gate=cast("Any", gate),
            status=GateStatus.PASS,
            tool="fake",
            tool_version="1",
            seconds=0.1,
        )
        for gate in LOCAL_GATES
    )
    return GateReport(
        schema_version=1,
        project=project,
        story_id=story_id,
        base_sha=base_sha,
        head_sha=head_sha,
        ran_at="2026-11-25T10:00:00Z",
        stage=cast("Literal['local', 'ci']", stage),
        results=results,
        coverage_pct=100.0,
        passed=True,
        blocked_reasons=(),
    )


@dataclass
class GateSpy:
    """Replaces run_gates: a passing report built for exactly the project it is given."""

    projects: list[str] = field(default_factory=list[str])

    def __call__(
        self,
        worktree: Path,
        *,
        base: str,
        story_id: str,
        stage: Literal["local", "ci"],
        project: str | None = None,
        factory_root: Path | None = None,
    ) -> GateReport:
        name = "" if project is None else project
        self.projects.append(name)
        head = (
            git(worktree, "rev-parse", "HEAD")
            if (worktree / ".git").exists()
            else "0" * 40
        )
        return passing_report(name, story_id, base, head, stage)


class ReviewerSpy:
    """Replaces CrossVendorReviewer: approves with the other vendor of every builder."""

    def __init__(self, **_wiring: object) -> None:
        pass

    def review(
        self,
        ticket: Ticket,
        wt: Worktree,
        pr: Any,
        built_by: frozenset[Vendor],
        *,
        gates: GateReport | None = None,
    ) -> tuple[Verdict, ...]:
        verdicts: list[Verdict] = []
        for vendor in sorted({other_vendor(v) for v in built_by}, key=str):
            verdicts.append(
                Verdict(
                    schema_version=1,
                    story_id=ticket.id,
                    head_sha=pr.head_sha,
                    nonce="nonce",
                    reviewer=vendor,
                    model=tier_models("T3")[vendor.value],
                    verdict="APPROVE",
                    blocking=cast("tuple[Blocking, ...]", ()),
                    criteria=tuple(
                        CriterionCheck(criterion=c, covered_by=("t",), ok=True)
                        for c in ticket.acceptance_criteria
                    ),
                    notes=(),
                )
            )
        return tuple(verdicts)


# ----------------------------------------------------------- loop with fakes


class _Unused:
    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"{name} must not be reached in this test")


def drive_loop(
    product: Product,
    story_ids: Sequence[str],
    build_runners: Callable[[GitWorktrees, FileJobStore], Mapping[Vendor, AgentRunner]],
    *,
    prepare: Callable[[GitWorktrees, FileJobStore], None] | None = None,
) -> None:
    """One RunLoop over fake or fake-launched agents. Gates, PRs and reviews are unused."""
    worktrees = product.worktrees()
    tickets = tuple(make_ticket(ticket_spec(story)) for story in story_ids)
    with FileJobStore(product.state_dir, PRODUCT) as jobs:
        if prepare is not None:
            prepare(worktrees, jobs)
        unused = cast("Any", _Unused())
        loop = RunLoop(
            project=PRODUCT,
            tickets=tickets,
            jobs=jobs,
            worktrees=worktrees,
            runners=build_runners(worktrees, jobs),
            gates=unused,
            opener=unused,
            reviewer=unused,
            host=LocalPrHost(product.prs_dir),
            ledger=Ledger(product.root / "ledger" / "spend-P1.csv"),
            routing=ROUTING_PATH,
        )
        loop.run()


def position_in_writing_tests(
    product: Product, worktrees: GitWorktrees, jobs: FileJobStore, story: str
) -> Worktree:
    """A job a crashed host left in WRITING_TESTS, with a prior-run marker that is garbage."""
    wt = worktrees.start(PRODUCT, story, TOUCHES)
    jobs.advance(story, State.QUEUED, reason="Ticket is ready to queue.")
    jobs.advance(story, State.READY, reason="Ticket readiness checks passed.")
    jobs.advance(story, State.PREPARING, reason="Ticket is ready to start.")
    jobs.advance(
        story,
        State.WRITING_TESTS,
        reason="Worktree is ready.",
        worktree=str(wt.path),
        base_sha=wt.base_sha,
        head_sha=wt.base_sha,
    )
    marker = product.state_dir.resolve() / PRODUCT / f"{story}.claude-before"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b"this is not a snapshot\n")
    return wt


# ------------------------------------------------------- fake launcher with prelude


def write_plan(path: Path, calls_dir: Path, steps: Sequence[dict[str, object]]) -> None:
    calls_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"calls_dir": str(calls_dir), "steps": list(steps), "exit": 0}),
        encoding="utf-8",
    )


def write_launcher(
    bin_dir: Path, plan: Path, prelude: Sequence[str] | None = None
) -> Path:
    """claude.cmd (Windows) or claude (elsewhere): an optional prelude, then fake_claude."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    if os.name == "nt":
        launcher = bin_dir / "claude.cmd"
        lines = ["@echo off"]
        if prelude:
            lines.append(" ".join(f'"{part}"' for part in (python, "-I", *prelude)))
        lines.append(f'"{python}" -I "{FAKE_CLAUDE}" "{plan}" %*')
        lines.append("exit /b %ERRORLEVEL%")
        launcher.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    else:
        launcher = bin_dir / "claude"
        lines = ["#!/bin/sh"]
        if prelude:
            lines.append(
                " ".join(shlex.quote(part) for part in (python, "-I", *prelude))
            )
        lines.append(
            f"exec {shlex.quote(python)} -I {shlex.quote(str(FAKE_CLAUDE))} "
            f'{shlex.quote(str(plan))} "$@"'
        )
        launcher.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        os.chmod(launcher, 0o755)
    return launcher


STDERR_PRELUDE = (
    "import sys\n"
    "sys.stderr.write('note: I looked at ' + sys.argv[1] + '\\n')\n"
    "sys.stderr.flush()\n"
)


def real_runners(
    worktrees: GitWorktrees,
    jobs: FileJobStore,
    product: Product,
    program: Path,
    forbidden: Path,
) -> dict[Vendor, AgentRunner]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().endswith("_API_KEY")
    }
    claude = ClaudeRunner(
        worktrees,
        state_dir=product.state_dir,
        forbidden_roots=(forbidden,),
        program=program,
        env=env,
        job_store=jobs,
    )
    codex = CodexRunner(
        worktrees,
        state_dir=product.state_dir,
        forbidden_roots=(forbidden,),
        program=program,
        env=env,
        job_store=jobs,
    )
    return {Vendor.CLAUDE: claude, Vendor.CODEX: codex}
