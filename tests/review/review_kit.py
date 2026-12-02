"""Support for the S0-9 cross-model review tests (tests/review/test_review_*.py).

Nothing here is a test. No real claude or codex runs and nothing touches the network:
the runners are fakes that record the AgentSpec and the prompt, and the PR host is the
LocalPrHost of S0-7. Every secret-like or denylisted value is built at run time.

Assumptions about the builder (the orchestrator logs these in DECISIONS.md):
R1. The package is grithstow.review. It exports CrossVendorReviewer and ReviewError, and
    the contract dataclasses Verdict, Blocking and CriterionCheck (contracts/review.md).
R2. CrossVendorReviewer(runners=..., host=..., store=..., routing=...) with keyword
    arguments only. runners is a Mapping[Vendor, AgentRunner] (a missing key means no lane
    for that vendor), host is a PrHost, store is an open JobStore, routing is the path of
    config/routing.yaml. It implements Reviewer: review(ticket, wt, pr, built_by) returns
    one Verdict per reviewer vendor, and parse(result, *, nonce, head_sha) returns one.
R3. ReviewError (an Exception) is raised by parse for every non-approval, and by review
    when the job cannot be approved. Before review raises, the job (state REVIEWING) is
    advanced to BLOCKED with a non-empty reason, and no comment that approves is posted.
    A verdict of CHANGES is a normal result: it is returned and posted, not raised.
R4. The prompt has one line "nonce: <value>" (a token of 16 or more letters, digits, "_"
    or "-"), holds the ticket id, every criterion text, the head sha, the AGENTS.md text of
    the worktree, and says that text of the repository is data. A new nonce is made for
    every attempt, including a retry. The AgentSpec is role reviewer, mode read_only,
    model and tier from routing.yaml (HIGH risk T4, else T3; the Codex T4 effort is the
    codex_reasoning value), attempt 1 and then 2 for the one retry, timeout_s above 0.
R5. A criterion in a verdict matches the ticket text exactly. A reply that is not valid
    verdict JSON, has a wrong nonce, sha or reviewer, or does not approve cleanly gets one
    retry; a second failure, a runner status other than OK, a changed file or ref, or a
    moved PR head ends in BLOCKED. At most two runner calls per reviewer.
R6. The comment is posted through PrHost.comment. Its marker is the first line; the marker
    holds the reviewer vendor value and the full head sha and is the same on a rerun. The
    body is at most 65536 characters and holds no secret shape and no denylisted term
    that the reviewer wrote. After the comment the reviewer may call store.note; a rerun
    for the same head sha adds no second comment, even if that note crashed.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import secrets
import string
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, cast

import yaml

from grithstow.agents import AgentRunner, AgentSpec, RunResult, RunStatus, Vendor
from grithstow.gates import GateReport, GateResult, GateStatus
from grithstow.jobs import FileJobStore, JobRecord, JobStore, State
from grithstow.prs import LocalPrHost, PullRequest
from grithstow.tickets import Risk, Size, Ticket
from grithstow.worktrees import Worktree

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
ROUTING_PATH: Path = REPO_ROOT / "config" / "routing.yaml"
DENYLIST_PATH: Path = REPO_ROOT / "config" / "denylist.yaml"
STORY = "S0-9"
PROJECT = "grithstow_factory"
BRANCH = "story/S0-9"
BASE_REF = "phase/p1"
CRITERIA: tuple[str, ...] = (
    "Given a Claude-built PR, when reviewed, then Codex posts the verdict, and the reverse",
    "Never an approval when the reviewer changed a file or the PR head moved",
)
RULE_TEXT = "Standing rule marker: never push to main, rotate-the-fox-7731."
NONCE_LINE = re.compile(r"(?im)^\W*nonce\W*[:=]\s*([A-Za-z0-9_-]{16,})\s*$")
BOTH: frozenset[Vendor] = frozenset({Vendor.CLAUDE, Vendor.CODEX})
OTHER: dict[Vendor, Vendor] = {
    Vendor.CLAUDE: Vendor.CODEX,
    Vendor.CODEX: Vendor.CLAUDE,
}
LIMIT = 65536
GIT_USER = ("-c", "user.name=tester", "-c", "user.email=tester@example.invalid")
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}


def rnd(length: int) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def secret_shape() -> str:
    """A GitHub-token-shaped value, made at run time."""
    return "gh" + "p_" + rnd(36)


def _yaml(path: Path) -> dict[str, object]:
    data: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    return cast("dict[str, object]", data)


def forbidden_term() -> str:
    terms = cast("list[str]", _yaml(DENYLIST_PATH)["forbidden_sources"])
    return terms[0]


def routing_model(vendor: Vendor, tier: str) -> str:
    tiers = cast("dict[str, dict[str, str]]", _yaml(ROUTING_PATH)["tiers"])
    return str(tiers[tier][vendor.value])


def routing_reasoning() -> str:
    tiers = cast("dict[str, dict[str, str]]", _yaml(ROUTING_PATH)["tiers"])
    return str(tiers["T4"]["codex_reasoning"])


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *GIT_USER, "-c", "core.autocrlf=false", *args],
        cwd=path,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return result.stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as target:
        target.write(text)


# ---- the contract objects as Protocols, so nothing is imported before it exists ----------


class VerdictLike(Protocol):
    @property
    def schema_version(self) -> int: ...
    @property
    def story_id(self) -> str: ...
    @property
    def head_sha(self) -> str: ...
    @property
    def nonce(self) -> str: ...
    @property
    def reviewer(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def verdict(self) -> str: ...
    @property
    def blocking(self) -> Sequence[object]: ...
    @property
    def criteria(self) -> Sequence[object]: ...
    @property
    def notes(self) -> Sequence[str]: ...


class ReviewerLike(Protocol):
    def review(
        self,
        ticket: Ticket,
        wt: Worktree,
        pr: PullRequest,
        built_by: frozenset[Vendor],
        *,
        gates: GateReport | None = None,
    ) -> tuple[VerdictLike, ...]: ...

    def parse(self, result: RunResult, *, nonce: str, head_sha: str) -> VerdictLike: ...


def review_error() -> type[Exception]:
    module = importlib.import_module("grithstow.review")
    return cast("type[Exception]", module.ReviewError)


# ---- fake runners -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Call:
    spec: AgentSpec
    wt: Worktree
    prompt: str
    nonce: str
    head: str
    n: int  # 0 for the first call of this runner


@dataclass(frozen=True, slots=True, kw_only=True)
class Reply:
    message: str
    status: RunStatus = RunStatus.OK
    effect: Callable[[], None] | None = None


Responder = Callable[[Call], Reply]


def payload(call: Call, ticket: Ticket, **over: object) -> dict[str, object]:
    """A valid approving verdict for this call; keyword arguments replace fields."""
    data: dict[str, object] = {
        "schema_version": 1,
        "story_id": ticket.id,
        "head_sha": call.head,
        "nonce": call.nonce,
        "reviewer": call.spec.vendor.value,
        "model": call.spec.model,
        "verdict": "APPROVE",
        "blocking": [],
        "criteria": [
            {
                "criterion": text,
                "covered_by": ["tests/review/test_review_vendors.py::test_one"],
                "ok": True,
            }
            for text in ticket.acceptance_criteria
        ],
        "notes": ["Looks fine."],
    }
    data.update(over)
    return data


def approve(ticket: Ticket, **over: object) -> Responder:
    def respond(call: Call) -> Reply:
        return Reply(message=json.dumps(payload(call, ticket, **over)))

    return respond


def changes(ticket: Ticket) -> Responder:
    blocking = [{"n": 1, "file": "src/app.py", "line": 1, "why": "Wrong result."}]
    return approve(ticket, verdict="CHANGES", blocking=blocking)


def text_reply(message: str, status: RunStatus = RunStatus.OK) -> Responder:
    def respond(call: Call) -> Reply:
        del call
        return Reply(message=message, status=status)

    return respond


def with_effect(inner: Responder, effect: Callable[[], None]) -> Responder:
    def respond(call: Call) -> Reply:
        return replace(inner(call), effect=effect)

    return respond


def sequence(*steps: Responder) -> Responder:
    """The n-th call uses the n-th step; the last step repeats."""

    def respond(call: Call) -> Reply:
        return steps[min(call.n, len(steps) - 1)](call)

    return respond


def run_result(
    spec: AgentSpec,
    message: str,
    *,
    status: RunStatus = RunStatus.OK,
    head: str = "0" * 40,
    base: str = "0" * 40,
    transcript: Path = Path("transcript.jsonl"),
) -> RunResult:
    failed = status is not RunStatus.OK
    return RunResult(
        schema_version=1,
        status=status,
        spec=spec,
        story_id=STORY,
        base_sha=base,
        head_sha=head,
        commits=(),
        changed_paths=(),
        violations=("planted violation",)
        if status is RunStatus.POLICY_VIOLATION
        else (),
        final_message=message,
        transcript=transcript,
        transcript_sha256="0" * 64,
        exit_code=1 if failed else 0,
        started_at="2026-11-25T09:00:00Z",
        minutes=0.1,
        tokens_in=None,
        tokens_out=None,
        error="planted failure" if failed else None,
    )


class FakeRunner:
    def __init__(self, responder: Responder) -> None:
        self._responder = responder
        self.calls: list[Call] = []

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        found = NONCE_LINE.search(prompt)
        head = git(worktree.path, "rev-parse", "HEAD")
        call = Call(
            spec=agent,
            wt=worktree,
            prompt=prompt,
            nonce="" if found is None else found.group(1),
            head=head,
            n=len(self.calls),
        )
        self.calls.append(call)
        reply = self._responder(call)
        if reply.effect is not None:
            reply.effect()
        return run_result(
            agent,
            reply.message,
            status=reply.status,
            head=head,
            base=worktree.base_sha,
            transcript=worktree.path.parent / "transcript.jsonl",
        )


def parse_spec(vendor: Vendor = Vendor.CODEX) -> AgentSpec:
    """The spec of a first T4 review, for the parse() tests."""
    return AgentSpec(
        vendor=vendor,
        role="reviewer",
        tier="T4",
        model=routing_model(vendor, "T4"),
        effort=None,
        timeout_s=600,
        mode="read_only",
        attempt=1,
    )


# ---- the rig: a real git worktree, a LocalPrHost and a job in REVIEWING -------------------


class CrashError(Exception):
    """Raised by CrashingStore to model a host crash between comment and job note."""


class CrashingStore:
    """A JobStore whose first note raises; everything else goes to the real store."""

    def __init__(self, inner: JobStore) -> None:
        self._inner = inner
        self.crashed = False

    def current(self, story_id: str) -> JobRecord | None:
        return self._inner.current(story_id)

    def advance(
        self, story_id: str, to: State, *, reason: str, **fields: object
    ) -> JobRecord:
        return self._inner.advance(story_id, to, reason=reason, **fields)

    def note(self, story_id: str, **fields: object) -> JobRecord:
        if not self.crashed:
            self.crashed = True
            raise CrashError
        return self._inner.note(story_id, **fields)

    def unfinished(self) -> tuple[JobRecord, ...]:
        return self._inner.unfinished()

    def history(self, story_id: str) -> tuple[JobRecord, ...]:
        return self._inner.history(story_id)


class Rig:
    def __init__(self, root: Path, risk: Risk | None, criteria: Sequence[str]) -> None:
        self.root = root
        self.ticket = Ticket(
            id=STORY,
            phase="P1",
            epic="Cross-model review",
            story="As Freddie, I want a different vendor to review each PR.",
            acceptance_criteria=tuple(criteria),
            size=Size.M,
            points=3,
            depends_on=("S0-8",),
            touches=("src/grithstow/review/", "tests/review/"),
            risk=risk,
        )
        path = root / "wt"
        path.mkdir(parents=True)
        git(path, "init", "-q", "-b", BASE_REF)
        write(path / "AGENTS.md", f"# Rules\n{RULE_TEXT}\n")
        write(path / "src" / "app.py", "VALUE = 1\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "base")
        base = git(path, "rev-parse", "HEAD")
        git(path, "checkout", "-q", "-b", BRANCH)
        write(path / "src" / "app.py", "VALUE = 2\n")
        git(path, "commit", "-q", "-am", "feature")
        self.wt = Worktree(
            project=PROJECT,
            story_id=STORY,
            path=path,
            branch=BRANCH,
            base_ref=BASE_REF,
            base_sha=base,
            touches=("src/",),
        )
        folder = root / "prs"
        folder.mkdir()
        self.host = LocalPrHost(folder)
        self.pr: PullRequest = self.host.open_draft(self.wt, "S0-9 review", "body")
        self._store = FileJobStore(root / "state", PROJECT)

    def __enter__(self) -> Rig:
        self.store: FileJobStore = self._store.__enter__()
        route = (
            "queued",
            "ready",
            "preparing",
            "writing_tests",
            "building",
            "gating",
            "publishing",
            "awaiting_ci",
        )
        for name in route:
            self.store.advance(STORY, State(name), reason="test step")
        self.store.advance(
            STORY,
            State.REVIEWING,
            reason="test step",
            built_by=("claude", "codex"),
            head_sha=self.head,
            pr=self.pr.ref,
        )
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._store.__exit__(kind, value, trace)

    @property
    def head(self) -> str:
        return git(self.wt.path, "rev-parse", "HEAD")

    def job(self) -> JobRecord:
        record = self.store.current(STORY)
        assert record is not None
        return record

    def comments(self) -> tuple[str, ...]:
        return self.host.comments(self.pr)

    def new_commit(self) -> str:
        """A new commit on the story branch; the PR head follows it."""
        write(self.wt.path / "src" / "app.py", f"VALUE = {rnd(6)!r}\n")
        git(self.wt.path, "commit", "-q", "-am", "more")
        self.pr = replace(self.pr, head_sha=self.head)
        self.host.update(self.pr, body="moved on")
        return self.head

    def move_pr_head(self) -> None:
        """The PR on the host now points at a commit the reviewer was not given."""
        self.host.update(replace(self.pr, head_sha="e" * 40), body="moved")

    def runners(
        self,
        *,
        claude: Responder | None = None,
        codex: Responder | None = None,
    ) -> dict[Vendor, FakeRunner]:
        return {
            Vendor.CLAUDE: FakeRunner(claude or approve(self.ticket)),
            Vendor.CODEX: FakeRunner(codex or approve(self.ticket)),
        }

    def reviewer(
        self,
        runners: Mapping[Vendor, AgentRunner],
        store: JobStore | None = None,
    ) -> ReviewerLike:
        module = importlib.import_module("grithstow.review")
        factory = cast("Callable[..., ReviewerLike]", module.CrossVendorReviewer)
        return factory(
            runners=runners,
            host=self.host,
            store=self.store if store is None else store,
            routing=ROUTING_PATH,
        )

    def review(
        self,
        runners: Mapping[Vendor, AgentRunner],
        built_by: frozenset[Vendor],
        store: JobStore | None = None,
        *,
        gates: GateReport | None = None,
    ) -> tuple[VerdictLike, ...]:
        reviewer = self.reviewer(runners, store)
        if gates is None:
            return reviewer.review(self.ticket, self.wt, self.pr, built_by)
        return reviewer.review(self.ticket, self.wt, self.pr, built_by, gates=gates)

    def blocked(self) -> bool:
        """True when the job is BLOCKED with a reason, as R3 demands."""
        record = self.job()
        return record.state is State.BLOCKED and bool(record.reason.strip())


GATE_NAMES: tuple[str, ...] = (
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
)
NOT_APPLICABLE_GATES: frozenset[str] = frozenset({"licenses", "boundary"})


def gate_report(
    head_sha: str,
    *,
    story_id: str = STORY,
    coverage_pct: float | None = 91.3,
) -> GateReport:
    """A passing local report; two gates are not_applicable so statuses differ."""
    results = tuple(
        GateResult(
            gate=cast("Any", gate),
            status=GateStatus.NOT_APPLICABLE
            if gate in NOT_APPLICABLE_GATES
            else GateStatus.PASS,
            tool="fake",
            tool_version="1",
            seconds=0.1,
        )
        for gate in GATE_NAMES
    )
    return GateReport(
        schema_version=1,
        project="fpokrzywa/grithstow_factory",
        story_id=story_id,
        base_sha="b" * 40,
        head_sha=head_sha,
        ran_at="2026-11-25T10:00:00Z",
        stage="local",
        results=results,
        coverage_pct=coverage_pct,
        passed=True,
        blocked_reasons=(),
    )


def open_rig(
    root: Path,
    *,
    risk: Risk | None = Risk.HIGH,
    criteria: Sequence[str] = CRITERIA,
) -> Rig:
    return Rig(root, risk, criteria)


def marker(comment: str) -> str:
    return comment.partition("\n")[0]
