"""Support module for the S0-10 run loop tests (tests/loop/test_loop_*.py).

Nothing here is a test. Every test builds its own scratch repository, bare remote,
work_root, state folder, PR folder and ledger under pytest's tmp_path and writes
nothing elsewhere. The agents, the gate runner and the reviewer are fakes that obey
the Protocols of docs/contracts (AgentRunner, GateRunner, Reviewer); worktrees,
the job store, LocalPrHost and StoryPrOpener are the real S0-3, S0-4 and S0-7 code.
No test starts a real claude or codex and none uses the network.

Assumptions the tests make about the builder (the orchestrator logs them in
DECISIONS.md). The packages do not exist yet, so everything is imported lazily
through importlib and the tests fail on a missing module until S0-10 is built.

L1. grithstow.loop exports RunLoop and LoopConfigError.
    RunLoop(*, project, tickets, jobs, worktrees, runners, gates, opener, reviewer,
    host, ledger, routing, stop_file=None, plan_usage=None). All keyword-only.
    project is the worktree project name; tickets is a Sequence[Ticket] in the
    order the loop must take them; jobs is an open JobStore (the caller holds the
    FileJobStore lock); runners maps Vendor to AgentRunner; routing is the path of
    config/routing.yaml; host is the PrHost the opener also uses.
L2. RunLoop.run() -> None works until no story can make progress: every ticket is
    in_queue, merged, blocked or waiting (queued with a reason). It first resumes
    every unfinished job (jobs.unfinished()), in the order of tickets, then takes
    new stories in ticket order, one at a time. RunLoop.step() -> str | None takes
    the next eligible story to a resting state (in_queue or blocked) and returns its
    id, or None when nothing is eligible. Neither merges nor raises on a failing
    story; both can be called again and then change nothing.
L3. An ineligible ticket gets a job whose first record is QUEUED with a non-empty
    reason naming the cause (the unmerged dependency id, or missing touches,
    missing risk, needs split). It is never started: no worktree, no agent run.
    Ready = grithstow.tickets.is_ready with flags derived from the ticket (touches
    empty = missing_touches, risk None = missing_risk, XL = needs_split) and
    "merged" = jobs whose state is MERGED. When the dependency is merged the loop
    moves the job QUEUED -> READY. The private field does not change the route.
L4. A dependency cycle or a dependency on an id that is not in tickets makes the
    RunLoop constructor raise grithstow.loop.LoopConfigError (a ValueError). It
    starts nothing and writes no job file, worktree or ledger row.
L5. Routing (config/routing.yaml): test writer first, then builder. test_writer:
    mode edit, tier T2, vendor claude, model = tiers.T2.claude. Builder attempts:
    1 and 2 on T3 (codex, model tiers.T3.codex), 3 and 4 on T4 (model is one of
    the T4 entries of the file). A failed attempt (run not ok, red gates, CHANGES, a
    killed run excluded) gets exactly one retry on the same tier, then the tier goes
    up. At most 4 builder attempts (job attempt counter); then BLOCKED with a
    reason. A killed or timed out run counts as an attempt but a killed one does not
    raise the tier (job-state.md). When the codex lane is paused or over 80% the
    builder uses tiers.T3.claude instead (roles.builder.fallback).
L6. Each attempt of the builder starts from a clean worktree: the loop resets that
    worktree to the recorded head_sha (git reset --hard, untracked files removed
    inside the worktree only) before every run after the first, so leftovers of a
    timed out or killed run are never committed. If the runner raises AgentError
    (the adapter's "worktree must be reset"), the loop resets the same way and runs
    the step once more. Runners commit through Worktrees.commit (the host commits);
    the RunResult head_sha is the new head recorded in the job.
L7. built_by is the vendors of the builder role runs that committed code, sorted,
    in the job record (the test writer does not count: a mixed build would make
    every story mixed). Reviewers = Reviewer.review(ticket, wt, pr, frozenset of
    Vendor(built_by)); the loop never reviews itself and never asks for a review
    when built_by is empty or when the other vendor's lane is paused: that is
    BLOCKED with a reason that names the vendor. An approval needs every verdict to be
    APPROVE with head_sha equal to the PR head and the gated head. A verdict for
    another sha is not an approval; the loop asks once more, then BLOCKED. CHANGES
    sends the story back to BUILDING (reason non-empty) and the next builder prompt
    contains each blocking finding's why. Red gates do the same with each entry of
    blocked_reasons.
L8. The loop posts the verdicts itself: host.comment(pr, marker, body) with marker
    "grithstow:verdict:<reviewer vendor>:<head_sha>", one per reviewer and head sha.
    On resume in REVIEWING it reuses a posted verdict (reads host.comments) and does
    not ask the reviewer again.
L9. RATE_LIMITED pauses that vendor's lane for the rest of the run (no second call
    to it) and the attempt is logged "error". plan_usage(vendor) -> float | None is
    the plan usage as a fraction (config/spend.yaml: 0.80); at 0.80 or more the lane is
    paused before it is used; None never pauses. POLICY_VIOLATION is BLOCKED at once
    (one record, reason non-empty), nothing is gated, pushed or published, and the
    loop goes on with the next story.
L10. stop_file: if the file exists when the loop looks for the next story (before the
    first story and between stories), it takes no new story and returns. A story in
    hand is finished first. Nothing else reads it.
L11. The loop never calls anything but the Protocol methods of jobs, worktrees,
    host, runners, gates, opener and reviewer; it never moves a job to MERGED and the
    only ref that leaves the machine is refs/heads/story/<id>.
L12. Free text of a result (final_message, error) is never copied to the ledger, to a
    job record or to a PR comment; reasons are fixed sentences plus gate rules,
    finding texts and violation entries.
L13. A human may advance a BLOCKED job to READY with a reason; the loop then takes it
    again at its next run(). The attempt counter of the job store is not reset
    (job-state.md), so a job that was blocked after 4 attempts goes straight back to
    BLOCKED without a fifth run.
L14. grithstow.ledger exports COLUMNS (the 14 names of ledger/spend-P1.csv in
    order), LedgerRow and Ledger. LedgerRow(*, story_id, role, tier, model, attempt,
    result, minutes=0.0, tokens_in=None, tokens_out=None,
    plan_usage_pct_after=None, escalated_to="", phase="P1", timestamp_et=None);
    est_extra_dollars is always written as 0. Ledger(path).append(row) -> None and
    Ledger(path).rows() -> tuple[dict[str, str], ...]. The header is written when the
    file is new or empty; an existing file is only appended to. Lines end in LF;
    commas, quotes, CR and LF inside a cell never change the column count or add a
    line. None tokens are an empty cell, never 0. Roles are test_writer, builder,
    reviewer and gate; the gate row has tier T0. Every attempt appends one row when
    it ends: the run (result pass or error), the gate run (pass or fail-qa), each
    verdict (pass or fail-review). The escalated_to cell of the row that sent the
    story up a tier holds that tier (T4). After a kill the restarted loop writes the
    "error" row of the killed build; it never writes a row twice.
L15. A fresh process resumes after a kill: it stops the child recorded in the job
    (child_pid) if it still runs, resets the worktree to head_sha and redoes the step
    the last record names (job-state.md). Publish is find-or-create, so one PR.
L16. python -m grithstow (src/grithstow/__main__.py) is not driven by these tests,
    only that the module exists (it prints usage with --help and exits 0).
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import importlib
import io
import json
import os
import queue
import subprocess
import sys
import sysconfig
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, BinaryIO, Literal, cast

import yaml

from grithstow.agents import AgentError, AgentSpec, RunResult, RunStatus, Vendor
from grithstow.agents.process import start_time as process_start_time
from grithstow.gates import Finding, GateReport, GateResult, GateStatus
from grithstow.jobs import FileJobStore, JobRecord, JobStore, State
from grithstow.prs import LocalPrHost, PullRequest, StoryPrOpener
from grithstow.tickets import Risk, Size, Ticket
from grithstow.worktrees import GitWorktrees, Worktree

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
SRC: Path = REPO_ROOT / "src"
HERE: Path = Path(__file__).resolve().parent
ROUTING_PATH: Path = REPO_ROOT / "config" / "routing.yaml"
REAL_LEDGER: Path = REPO_ROOT / "ledger" / "spend-P1.csv"

PROJECT = "grithstow_factory"
REPORT_PROJECT = "fpokrzywa/grithstow_factory"
BASE_REF = "phase/p1"
TOUCHES: tuple[str, ...] = ("src/dummy/", "tests/dummy/")
WAIT_SECONDS = 180
VERDICT_PREFIX = "grithstow:verdict"
GRANDCHILD_STALE_SECONDS = 1.5

COLUMNS: tuple[str, ...] = (
    "timestamp_et",
    "phase",
    "story_id",
    "role",
    "tier",
    "model",
    "attempt",
    "result",
    "minutes",
    "tokens_in",
    "tokens_out",
    "plan_usage_pct_after",
    "est_extra_dollars",
    "escalated_to",
)
ROLES: frozenset[str] = frozenset({"test_writer", "builder", "reviewer", "gate"})
RESULTS: frozenset[str] = frozenset({"pass", "fail-qa", "fail-review", "error"})
LOCAL_GATES: tuple[str, ...] = (
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
)
FINISHED: frozenset[State] = frozenset(
    {State.QUEUED, State.IN_QUEUE, State.BLOCKED, State.MERGED}
)
MERGE_PATH: tuple[State, ...] = (
    State.READY,
    State.PREPARING,
    State.WRITING_TESTS,
    State.BUILDING,
    State.GATING,
    State.PUBLISHING,
    State.AWAITING_CI,
    State.REVIEWING,
    State.IN_QUEUE,
    State.MERGED,
)
KILL_POINTS: tuple[str, ...] = (
    "after_worktree",
    "during_build",
    "after_commit",
    "after_gates",
    "after_push",
    "after_pr",
    "after_verdict",
    "before_in_queue",
)

type Scenario = dict[str, Any]


# ------------------------------------------------------------------ lazy imports


def loop_api() -> ModuleType:
    return importlib.import_module("grithstow.loop")


def ledger_api() -> ModuleType:
    return importlib.import_module("grithstow.ledger")


def main_module() -> ModuleType:
    return importlib.import_module("grithstow.__main__")


# ------------------------------------------------------------------------- git


def _git_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if (not key.startswith("GIT_") or key == "GIT_TERMINAL_PROMPT")
        and not key.endswith("_API_KEY")
    }
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-c",
            "user.name=loop fixture",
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


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


# ----------------------------------------------------------------- routing data


def routing() -> dict[str, Any]:
    data: object = yaml.safe_load(ROUTING_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def tier_models(tier: str) -> dict[str, str]:
    tiers = cast(dict[str, Any], routing()["tiers"])
    entry = cast(dict[str, Any], tiers[tier])
    return {k: str(v) for k, v in entry.items()}


def other_vendor(vendor: Vendor) -> Vendor:
    return Vendor.CLAUDE if vendor is Vendor.CODEX else Vendor.CODEX


# --------------------------------------------------------------------- tickets


def ticket_spec(
    story_id: str,
    *,
    depends_on: Sequence[str] = (),
    touches: Sequence[str] | None = TOUCHES,
    risk: str | None = "LOW",
    private: bool = False,
    size: str = "S",
) -> dict[str, Any]:
    return {
        "id": story_id,
        "depends_on": list(depends_on),
        "touches": None if touches is None else list(touches),
        "risk": risk,
        "private": private,
        "size": size,
    }


def make_ticket(spec: Mapping[str, Any]) -> Ticket:
    size = Size(str(spec["size"]))
    points = {Size.XS: 1, Size.S: 2, Size.M: 3, Size.L: 5, Size.XL: 8}[size]
    touches = cast("list[str] | None", spec["touches"])
    risk = cast("str | None", spec["risk"])
    story_id = str(spec["id"])
    return Ticket(
        id=story_id,
        phase="P1",
        epic="Dummy",
        story=f"As Freddie I want dummy {story_id}.",
        acceptance_criteria=(
            f"Given {story_id}, when built, then src/dummy has its module",
        ),
        size=size,
        points=points,
        depends_on=tuple(cast("list[str]", spec["depends_on"])),
        touches=() if touches is None else tuple(touches),
        risk=None if risk is None else Risk(risk),
        private=bool(spec["private"]),
    )


def scenario(
    tickets: Sequence[dict[str, Any]],
    script: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]] | None = None,
    *,
    plan: Mapping[str, float] | None = None,
    spawn_child: bool = False,
) -> Scenario:
    return {
        "tickets": list(tickets),
        "script": {} if script is None else {k: dict(v) for k, v in script.items()},
        "plan": {} if plan is None else dict(plan),
        "spawn_child": spawn_child,
    }


def three_tickets() -> list[dict[str, Any]]:
    return [ticket_spec("D-1"), ticket_spec("D-2"), ticket_spec("D-3")]


# ---------------------------------------------------------------------- world


class _Hang:
    """Blocks forever once a kill point is reached; the test kills the process."""

    @staticmethod
    def now(world: World, point: str) -> None:
        if world.kill_at != point:
            return
        world.log("reached", point=point)
        print(f"REACHED {point}", flush=True)
        while True:
            time.sleep(1)


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.scenario = cast(
            Scenario, json.loads((root / "scenario.json").read_text(encoding="utf-8"))
        )
        self.tickets: tuple[Ticket, ...] = tuple(
            make_ticket(spec) for spec in self.scenario["tickets"]
        )
        self.remote = root / "remote.git"
        self.repo = root / "repo"
        self.work_root = root / "work"
        self.state_dir = root / "state"
        self.prs_dir = root / "prs"
        self.ledger_path = root / "ledger" / "spend-P1.csv"
        self.events_path = root / "events.jsonl"
        self.stop_file = root / "STOP"
        self.heartbeat = root / "heartbeat.txt"
        self.stop_grandchild = root / "grandchild.stop"
        self.pid_file = root / "grandchild.pid"
        self.kill_at = ""
        self.jobs: JobStore | None = None
        self.real_worktrees = GitWorktrees(
            self.repo,
            project=PROJECT,
            work_root=self.work_root,
            base_ref=BASE_REF,
            sync=_no_sync,
            temp_roots=(),
        )
        self.real_host = LocalPrHost(self.prs_dir)

    # ---- event log (survives a kill; one JSON object per line)

    def log(self, kind: str, **fields: object) -> None:
        line = json.dumps({"ev": kind, **fields}) + "\n"
        with self.events_path.open("ab") as handle:
            handle.write(line.encode("utf-8"))

    def events(self, kind: str | None = None, **match: object) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        found: list[dict[str, Any]] = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            event = cast(dict[str, Any], json.loads(line))
            if kind is not None and event["ev"] != kind:
                continue
            if all(event.get(key) == value for key, value in match.items()):
                found.append(event)
        return found

    def count(self, kind: str, **match: object) -> int:
        return len(self.events(kind, **match))

    def script(self, story: str, role: str, nth: int) -> dict[str, Any]:
        script = cast(
            dict[str, dict[str, list[dict[str, Any]]]], self.scenario["script"]
        )
        items = script.get(story, {}).get(role, [])
        if not items:
            return {}
        return items[min(nth, len(items) - 1)]

    def active_count(self) -> int:
        folder = self.state_dir / PROJECT
        active = 0
        if not folder.exists():
            return 0
        for path in folder.glob("*.jsonl"):
            lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln]
            if not lines:
                continue
            state = State(cast(dict[str, Any], json.loads(lines[-1]))["state"])
            if state not in FINISHED:
                active += 1
        return active

    # ---- derived facts

    def remote_branch_sha(self, story: str) -> str | None:
        proc = run_git(
            self.remote, "rev-parse", "--verify", "--quiet", f"refs/heads/story/{story}"
        )
        return proc.stdout.strip() if proc.returncode == 0 else None

    def remote_refs(self) -> set[str]:
        out = git(self.remote, "for-each-ref", "--format=%(refname)")
        return set(out.splitlines())

    def base_sha(self) -> str:
        return git(self.repo, "rev-parse", f"refs/heads/{BASE_REF}")

    def branch_commit_count(self, story: str) -> int:
        return int(git(self.repo, "rev-list", "--count", f"{BASE_REF}..story/{story}"))

    def branch_head(self, story: str) -> str:
        return git(self.repo, "rev-parse", f"refs/heads/story/{story}")

    def remote_ref(self, ref: str) -> str:
        return git(self.remote, "rev-parse", f"refs/heads/{ref}")

    def show(self, story: str, path: str) -> str:
        return git(self.repo, "show", f"story/{story}:{path}")

    def branch_tree(self, story: str) -> str:
        return git(self.repo, "rev-parse", f"story/{story}^{{tree}}")

    def branch_files(self, story: str) -> set[str]:
        out = git(self.repo, "ls-tree", "-r", "--name-only", f"story/{story}")
        return set(out.splitlines())

    def pr(self, story: str) -> PullRequest | None:
        return self.real_host.find(f"story/{story}")

    def pr_files(self) -> list[Path]:
        return sorted(self.prs_dir.glob("*.json")) if self.prs_dir.exists() else []

    def verdict_comments(self, story: str) -> list[str]:
        pr = self.pr(story)
        if pr is None:
            return []
        return [c for c in self.real_host.comments(pr) if VERDICT_PREFIX in c]

    def ledger_rows(self) -> list[dict[str, str]]:
        return read_ledger(self.ledger_path)

    def job_files_text(self) -> str:
        folder = self.state_dir
        parts = [p.read_text(encoding="utf-8") for p in sorted(folder.rglob("*.jsonl"))]
        return "\n".join(parts)

    def states(self) -> dict[str, JobRecord | None]:
        with FileJobStore(self.state_dir, PROJECT) as store:
            return {t.id: store.current(t.id) for t in self.tickets}

    def state_of(self, story: str) -> State:
        record = self.states()[story]
        assert record is not None, f"no job for {story}"
        return record.state

    def history(self, story: str) -> tuple[JobRecord, ...]:
        with FileJobStore(self.state_dir, PROJECT) as store:
            return store.history(story)

    # ---- the loop under test

    def make_loop(self, store: JobStore, *, reviewer: Any | None = None) -> Any:
        api = loop_api()
        ledger = ledger_api().Ledger(self.ledger_path)
        worktrees = HookedWorktrees(self)
        host = HookedHost(self)
        plan = cast(dict[str, float], self.scenario["plan"])

        def plan_usage(vendor: Vendor) -> float | None:
            return plan.get(vendor.value)

        opener = StoryPrOpener(
            worktrees,
            host,
            ticket_url="https://example.invalid/tickets",
            remote_sha=lambda wt: self.remote_branch_sha(wt.story_id),
        )
        return api.RunLoop(
            project=PROJECT,
            tickets=self.tickets,
            jobs=HookedJobs(self, store),
            worktrees=worktrees,
            runners={
                Vendor.CODEX: FakeRunner(self, Vendor.CODEX),
                Vendor.CLAUDE: FakeRunner(self, Vendor.CLAUDE),
            },
            gates=FakeGates(self),
            opener=opener,
            reviewer=FakeReviewer(self) if reviewer is None else reviewer,
            host=host,
            ledger=ledger,
            routing=ROUTING_PATH,
            stop_file=self.stop_file,
            plan_usage=plan_usage,
        )

    def run_in_process(self) -> None:
        with FileJobStore(self.state_dir, PROJECT) as store:
            self.jobs = store
            self.make_loop(store).run()

    def step_in_process(self) -> str | None:
        with FileJobStore(self.state_dir, PROJECT) as store:
            self.jobs = store
            return cast("str | None", self.make_loop(store).step())


def _no_sync(path: Path) -> None:
    return None


def build_world(root: Path, scenario_data: Scenario) -> World:
    root.mkdir(parents=True, exist_ok=True)
    for folder in (root, *root.parents):
        if (folder / ".git").exists():
            raise AssertionError(f"{root} is inside the git checkout {folder}")
    remote = root / "remote.git"
    git(root, "init", "-q", "--bare", remote.as_posix())
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", BASE_REF)
    git(repo, "config", "user.name", "Loop Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "core.autocrlf", "false")
    write_text(repo / "README.md", "scratch base\n")
    write_text(repo / "src" / "dummy" / "__init__.py", "")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "remote", "add", "origin", remote.as_posix())
    git(repo, "push", "-q", "origin", f"{BASE_REF}:refs/heads/{BASE_REF}")
    (root / "prs").mkdir()
    write_text(root / "scenario.json", json.dumps(scenario_data))
    return World(root)


# ------------------------------------------------------------------ hooked parts


class HookedJobs:
    """A JobStore that can hang just before a story enters in_queue."""

    def __init__(self, world: World, inner: JobStore) -> None:
        self._world = world
        self._inner = inner

    def current(self, story_id: str) -> JobRecord | None:
        return self._inner.current(story_id)

    def advance(
        self, story_id: str, to: State, *, reason: str, **fields: object
    ) -> JobRecord:
        self._world.log("advance", story=story_id, to=to.value, reason=reason)
        if to is State.IN_QUEUE:
            _Hang.now(self._world, "before_in_queue")
        return self._inner.advance(story_id, to, reason=reason, **fields)

    def note(self, story_id: str, **fields: object) -> JobRecord:
        return self._inner.note(story_id, **fields)

    def unfinished(self) -> tuple[JobRecord, ...]:
        return self._inner.unfinished()

    def history(self, story_id: str) -> tuple[JobRecord, ...]:
        return self._inner.history(story_id)


class HookedWorktrees:
    """The real GitWorktrees behind the four Protocol methods and nothing else."""

    def __init__(self, world: World) -> None:
        self._world = world
        self._inner = world.real_worktrees

    def start(self, project: str, story_id: str, touches: tuple[str, ...]) -> Worktree:
        wt = self._inner.start(project, story_id, touches)
        self._world.log("wt_start", story=story_id, active=self._world.active_count())
        _Hang.now(self._world, "after_worktree")
        return wt

    def finish(self, wt: Worktree) -> None:
        self._world.log("wt_finish", story=wt.story_id)
        self._inner.finish(wt)

    def commit(self, wt: Worktree, message: str, paths: tuple[str, ...]) -> str:
        return self._inner.commit(wt, message, paths)

    def push(self, wt: Worktree) -> None:
        self._world.log("push", story=wt.story_id, branch=wt.branch)
        self._inner.push(wt)
        _Hang.now(self._world, "after_push")


class HookedHost:
    def __init__(self, world: World) -> None:
        self._world = world
        self._inner = world.real_host

    def find(self, head_branch: str) -> PullRequest | None:
        return self._inner.find(head_branch)

    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest:
        pr = self._inner.open_draft(wt, title, body)
        self._world.log("pr_open", story=wt.story_id)
        _Hang.now(self._world, "after_pr")
        return pr

    def update(self, pr: PullRequest, *, body: str) -> None:
        self._world.log("pr_update", branch=pr.head_branch)
        self._inner.update(pr, body=body)

    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        self._inner.comment(pr, marker, body)
        self._world.log("comment", branch=pr.head_branch, marker=marker)
        if marker.startswith(VERDICT_PREFIX):
            _Hang.now(self._world, "after_verdict")

    def comments(self, pr: PullRequest) -> tuple[str, ...]:
        return self._inner.comments(pr)

    def ci(self, sha: str) -> Literal["none", "pending", "success", "failure"]:
        return self._inner.ci(sha)


# ------------------------------------------------- review types (S0-9 not built yet)
# Same names and fields as docs/contracts/review.md; the loop only reads attributes.


@dataclass(frozen=True, slots=True, kw_only=True)
class Blocking:
    n: int
    file: str
    line: int | None
    why: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CriterionCheck:
    criterion: str
    covered_by: tuple[str, ...]
    ok: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    schema_version: int
    story_id: str
    head_sha: str
    nonce: str
    reviewer: Vendor
    model: str
    verdict: Literal["APPROVE", "CHANGES"]
    blocking: tuple[Blocking, ...]
    criteria: tuple[CriterionCheck, ...]
    notes: tuple[str, ...]


# ---------------------------------------------------------------- fake agents


def _spawn_grandchild(world: World) -> int:
    code = (
        "import pathlib, sys, time\n"
        "hb, stop = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
        "end = time.time() + 120\n"
        "while time.time() < end and not stop.exists():\n"
        "    hb.write_text(str(time.time()))\n"
        "    time.sleep(0.2)\n"
    )
    proc = subprocess.Popen(
        [
            _python(),
            "-c",
            code,
            str(world.heartbeat),
            str(world.stop_grandchild),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    world.pid_file.write_text(str(proc.pid), encoding="ascii")
    # The loop is killed only once the child really runs (its first heartbeat).
    deadline = time.monotonic() + 30
    while not world.heartbeat.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return proc.pid


def _clean(path: Path) -> bool:
    return run_git(path, "status", "--porcelain", "--untracked-files=all").stdout == ""


class FakeRunner:
    """An AgentRunner. The host commits what the fake edits, as the adapters do."""

    def __init__(self, world: World, vendor: Vendor) -> None:
        self.world = world
        self.vendor = vendor

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        world = self.world
        story = worktree.story_id
        nth = world.count("run", story=story, role=agent.role)
        behavior = world.script(story, agent.role, nth)
        world.log(
            "run",
            story=story,
            vendor=self.vendor.value,
            spec_vendor=agent.vendor.value,
            role=agent.role,
            tier=agent.tier,
            model=agent.model,
            effort=agent.effort,
            attempt=agent.attempt,
            mode=agent.mode,
            prompt=prompt,
            active=world.active_count(),
            clean=_clean(worktree.path),
        )
        started = time.monotonic()
        if behavior.get("raise") == "reset":
            write_text(worktree.path / "src" / "dummy" / "junk.txt", "junk\n")
            raise AgentError("The worktree must be reset before the next run.")
        status = RunStatus(str(behavior.get("status", "ok")))
        if behavior.get("leftover") or status is RunStatus.TIMEOUT:
            write_text(worktree.path / "src" / "dummy" / "leftover.txt", "partial\n")
        if (
            world.scenario["spawn_child"]
            and world.kill_at == "during_build"
            and agent.role == "builder"
            and nth == 0
            and world.jobs is not None
        ):
            pid = _spawn_grandchild(world)
            world.jobs.note(
                story,
                child_pid=pid,
                # The OS start stamp the adapters record, so a resume can match it.
                child_started=process_start_time(pid) or "",
            )
        commits: tuple[str, ...] = ()
        changed: tuple[str, ...] = ()
        if status is RunStatus.OK and agent.mode == "edit":
            rel = (
                f"tests/dummy/test_{story.lower().replace('-', '_')}.py"
                if agent.role == "test_writer"
                else f"src/dummy/{story.lower().replace('-', '_')}.py"
            )
            count = int(
                git(worktree.path, "rev-list", "--count", f"{worktree.base_sha}..HEAD")
            )
            write_text(worktree.path / rel, f"VALUE = {count}\n")
            if agent.role == "builder":
                _Hang.now(world, "during_build")
            message = (
                f"{story}: {agent.role} attempt {agent.attempt}\n\n"
                f"Story: {story}\nBuilt-By: {agent.vendor.value}/{agent.model}\n"
                f"Attempt: {agent.attempt}\n"
            )
            sha = world.real_worktrees.commit(worktree, message, (rel,))
            commits = (sha,)
            changed = (rel,)
            if agent.role == "builder":
                _Hang.now(world, "after_commit")
        elif agent.role == "builder":
            _Hang.now(world, "during_build")
        head = git(worktree.path, "rev-parse", "HEAD")
        violations = (
            ("edit outside touches: README.md",)
            if status is RunStatus.POLICY_VIOLATION
            else ()
        )
        transcript = world.root / "transcripts" / f"{story}-{agent.role}-{nth}.jsonl"
        write_text(transcript, '{"fake": true}\n')
        secret = str(behavior.get("secret", ""))
        return RunResult(
            schema_version=1,
            status=status,
            spec=agent,
            story_id=story,
            base_sha=worktree.base_sha,
            head_sha=head,
            commits=commits,
            changed_paths=changed,
            violations=violations,
            final_message=f"done {secret}",
            transcript=transcript,
            transcript_sha256=hashlib.sha256(transcript.read_bytes()).hexdigest(),
            exit_code=0 if status is RunStatus.OK else 1,
            started_at="2026-11-25T10:00:00Z",
            minutes=round((time.monotonic() - started) / 60, 4),
            tokens_in=None if agent.role == "test_writer" else 1200,
            tokens_out=None if agent.role == "test_writer" else 800,
            error=None if status is RunStatus.OK else f"failed {secret}",
        )


def _passing_results() -> tuple[GateResult, ...]:
    return tuple(
        GateResult(
            gate=cast(Any, gate),
            status=GateStatus.PASS,
            tool="fake",
            tool_version="1",
            seconds=0.1,
        )
        for gate in LOCAL_GATES
    )


class FakeGates:
    """A GateRunner that certifies the branch head, red or stale on request."""

    def __init__(self, world: World) -> None:
        self.world = world

    def run(
        self,
        worktree: Path,
        *,
        base_sha: str,
        story_id: str,
        stage: Literal["local", "ci"],
    ) -> GateReport:
        world = self.world
        nth = world.count("gate", story=story_id)
        behavior = world.script(story_id, "gate", nth)
        head = git(worktree, "rev-parse", "HEAD")
        world.log(
            "gate",
            story=story_id,
            head=head,
            active=world.active_count(),
            remote_has_branch=world.remote_branch_sha(story_id) is not None,
            pr_exists=world.pr(story_id) is not None,
        )
        results = _passing_results()
        passed = True
        reasons: tuple[str, ...] = ()
        if behavior.get("red"):
            rule = str(behavior.get("rule", "lint.F401"))
            results = (
                GateResult(
                    gate="lint",
                    status=GateStatus.FAIL,
                    tool="fake",
                    tool_version="1",
                    seconds=0.1,
                    findings=(
                        Finding(
                            rule=rule,
                            path="src/dummy/x.py",
                            line=1,
                            message="fixed reason",
                        ),
                    ),
                ),
                *results[1:],
            )
            passed = False
            reasons = (f"lint: {rule}",)
        if behavior.get("stale"):
            head = "0" * 40
        if behavior.get("stop"):
            world.stop_file.write_text("stop", encoding="ascii")
        report = GateReport(
            schema_version=1,
            project=REPORT_PROJECT,
            story_id=story_id,
            base_sha=base_sha,
            head_sha=head,
            ran_at="2026-11-25T10:00:00Z",
            stage=stage,
            results=results,
            coverage_pct=100.0,
            passed=passed,
            blocked_reasons=reasons,
        )
        _Hang.now(world, "after_gates")
        return report


class FakeReviewer:
    """A Reviewer: the other vendor of every built_by vendor, approving by default."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.gates_seen: list[GateReport | None] = []

    def review(
        self,
        ticket: Ticket,
        wt: Worktree,
        pr: PullRequest,
        built_by: frozenset[Vendor],
        *,
        gates: GateReport | None = None,
    ) -> tuple[Verdict, ...]:
        world = self.world
        self.gates_seen.append(gates)
        nth = world.count("review", story=ticket.id)
        behavior = world.script(ticket.id, "reviewer", nth)
        world.log(
            "review",
            story=ticket.id,
            built_by=sorted(v.value for v in built_by),
            head=pr.head_sha,
            active=world.active_count(),
        )
        verdicts: list[Verdict] = []
        for vendor in sorted({other_vendor(v) for v in built_by}, key=str):
            changes = behavior.get("changes")
            wrong = bool(behavior.get("wrong_sha"))
            verdicts.append(
                Verdict(
                    schema_version=1,
                    story_id=ticket.id,
                    head_sha="f" * 40 if wrong else pr.head_sha,
                    nonce="nonce",
                    reviewer=vendor,
                    model=tier_models("T4" if ticket.risk is Risk.HIGH else "T3")[
                        vendor.value
                    ],
                    verdict="CHANGES" if changes else "APPROVE",
                    blocking=(
                        (
                            Blocking(
                                n=1, file="src/dummy/x.py", line=1, why=str(changes)
                            ),
                        )
                        if changes
                        else ()
                    ),
                    criteria=tuple(
                        CriterionCheck(criterion=c, covered_by=("t",), ok=True)
                        for c in ticket.acceptance_criteria
                    ),
                    notes=(),
                )
            )
        return tuple(verdicts)

    def parse(self, result: RunResult, *, nonce: str, head_sha: str) -> Verdict:
        raise NotImplementedError


# ----------------------------------------------------------------- ledger reads


def read_ledger(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def ledger_keys(rows: Sequence[Mapping[str, str]]) -> list[tuple[str, ...]]:
    return [
        (r["story_id"], r["role"], r["attempt"], r["model"], r["result"]) for r in rows
    ]


def rows_for(world: World, story: str, role: str | None = None) -> list[dict[str, str]]:
    return [
        r
        for r in world.ledger_rows()
        if r["story_id"] == story and (role is None or r["role"] == role)
    ]


def csv_text(rows: Sequence[Sequence[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerows(rows)
    return out.getvalue()


# --------------------------------------------------------------- job-state helper


def force_merged(world: World, story: str) -> None:
    """Walk a queued job to MERGED by hand, as the integrator would (test setup)."""
    with FileJobStore(world.state_dir, PROJECT) as store:
        if store.current(story) is None:
            store.advance(story, State.QUEUED, reason="setup")
        for state in MERGE_PATH:
            store.advance(story, state, reason="setup")


def human_ready(world: World, story: str, reason: str = "fixed by hand") -> None:
    with FileJobStore(world.state_dir, PROJECT) as store:
        store.advance(story, State.READY, reason=reason)


# ------------------------------------------------------------- child processes


def _python() -> str:
    return str(getattr(sys, "_base_executable", "") or sys.executable)


def child_env() -> dict[str, str]:
    paths = [
        str(SRC),
        str(HERE),
        sysconfig.get_paths()["purelib"],
        sysconfig.get_paths()["platlib"],
    ]
    extra = os.environ.get("PYTHONPATH")
    if extra:
        paths.append(extra)
    env = _git_env()
    env.update(
        {
            "PYTHONPATH": os.pathsep.join(paths),
            "PYTHONDONTWRITEBYTECODE": "1",
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        }
    )
    return env


CHILD_CODE = (
    "import sys\nimport loop_kit\nloop_kit.child_main(sys.argv[1], sys.argv[2])\n"
)


def child_main(root: str, kill_at: str) -> None:
    world = World(Path(root))
    world.kill_at = kill_at
    with FileJobStore(world.state_dir, PROJECT) as store:
        world.jobs = store
        world.make_loop(store).run()
    print("DONE", flush=True)


class Child:
    """A python process running the loop; stdout lines arrive on a queue."""

    def __init__(self, root: Path, kill_at: str) -> None:
        self._stderr_path = root / f"child-{kill_at or 'plain'}.err"
        self._stderr: BinaryIO = self._stderr_path.open("wb")
        self.proc: subprocess.Popen[str] = subprocess.Popen(
            [_python(), "-u", "-c", CHILD_CODE, str(root), kill_at],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            env=child_env(),
            text=True,
            encoding="utf-8",
        )
        self._lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        out = self.proc.stdout
        assert out is not None
        for line in out:
            self._lines.put(line.rstrip("\n"))
        self._lines.put(None)

    def stderr(self) -> str:
        self._stderr.flush()
        return self._stderr_path.read_text(encoding="utf-8", errors="replace")

    def expect(self, prefix: str) -> str:
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            try:
                line = self._lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(
                    f"timed out waiting for {prefix!r}; stderr: {self.stderr()}"
                ) from None
            if line is None:
                raise AssertionError(
                    f"child exited before {prefix!r}; stderr: {self.stderr()}"
                )
            if line.startswith(prefix):
                return line

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=WAIT_SECONDS)
        self._stderr.close()


def run_child_to_end(root: Path, kill_at: str = "") -> None:
    child = Child(root, kill_at)
    try:
        child.expect("DONE")
        assert child.proc.wait(timeout=WAIT_SECONDS) == 0, child.stderr()
    finally:
        child.kill()


def run_child_until_killed(root: Path, point: str) -> None:
    child = Child(root, point)
    try:
        child.expect(f"REACHED {point}")
    finally:
        child.kill()


def stop_grandchild(world: World) -> None:
    """Test cleanup: let the heartbeat process this test's loop started end."""
    world.stop_grandchild.write_text("stop", encoding="ascii")
    if world.pid_file.exists():
        pid = int(world.pid_file.read_text(encoding="ascii"))
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True,
                check=False,
            )
        else:
            with contextlib.suppress(OSError):
                os.kill(pid, 9)


def heartbeat_stopped(world: World, wait: float = 15.0) -> bool:
    """True once the heartbeat file has not been written for a while."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            last = float(world.heartbeat.read_text(encoding="ascii"))
        except (OSError, ValueError):
            last = 0.0
        if time.time() - last > GRANDCHILD_STALE_SECONDS:
            return True
        time.sleep(0.25)
    return False


def check_columns(rows: Sequence[Mapping[str, str]]) -> None:
    for row in rows:
        assert tuple(row.keys()) == COLUMNS
        assert row["role"] in ROLES
        assert row["result"] in RESULTS
        assert row["est_extra_dollars"] == "0"
        assert row["phase"] == "P1"
        assert row["attempt"].isdigit()
        float(row["minutes"])


def prompts(world: World, story: str, role: str) -> list[str]:
    return [str(e["prompt"]) for e in world.events("run", story=story, role=role)]


def tiers(world: World, story: str, role: str) -> list[str]:
    return [str(e["tier"]) for e in world.events("run", story=story, role=role)]


def rest_states(world: World) -> dict[str, State]:
    return {
        story: record.state
        for story, record in world.states().items()
        if record is not None
    }


def always(**behavior: object) -> list[dict[str, object]]:
    """A script that repeats one behavior for every call."""
    return [dict(behavior)]
