from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Protocol, cast

import yaml

from grithstow.agents import (
    AgentError,
    AgentRunner,
    AgentSpec,
    RunResult,
    RunStatus,
    Vendor,
)
from grithstow.agents.process import stop_orphan
from grithstow.agents.transcript import redact
from grithstow.gates import GateReport, GateStatus
from grithstow.gates.models import GateError, report_to_json
from grithstow.jobs import JobRecord, JobStore, State
from grithstow.ledger import Ledger, LedgerError, LedgerRow
from grithstow.prs import PrHost, PullRequest, data
from grithstow.prs.story import worktree_head
from grithstow.review import ReviewError, Verdict
from grithstow.tickets import Flag, Risk, Size, Ticket, is_ready
from grithstow.tickets.validation import dependency_errors
from grithstow.worktrees import Worktree, WorktreeError
from grithstow.worktrees.model import Worktrees

from .journal import read_receipt, read_report, write_receipt
from .worktree import reset, unblocked_head

_OTHER = {Vendor.CLAUDE: Vendor.CODEX, Vendor.CODEX: Vendor.CLAUDE}
_RESTING = {State.QUEUED, State.BLOCKED, State.IN_QUEUE, State.MERGED}
_POLICY_GATES = {"secrets", "licenses", "forbidden_source", "boundary"}
_BUILD_FAILURE = "Builder run failed."
_KILLED = "Interrupted builder attempt."
_WRITER_PAUSED = "Test writer lane rate limited."


class LoopConfigError(ValueError):
    """The loop cannot safely start with this configuration."""


class GateRunner(Protocol):
    def run(
        self,
        worktree: Path,
        *,
        base_sha: str,
        story_id: str,
        stage: Literal["local", "ci"],
    ) -> GateReport: ...


class PrOpener(Protocol):
    def publish(
        self, ticket: Ticket, wt: Worktree, gates: GateReport
    ) -> PullRequest: ...


class Reviewer(Protocol):
    def review(
        self,
        ticket: Ticket,
        wt: Worktree,
        pr: PullRequest,
        built_by: frozenset[Vendor],
        *,
        gates: GateReport,
    ) -> tuple[Verdict, ...]: ...


@dataclass(frozen=True)
class EditReceipt:
    row: LedgerRow
    status: RunStatus
    head: str
    committed: bool
    vendor: Vendor
    killed: bool


def _config(path: Path) -> dict[str, object]:
    raw: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data.record(raw)


class RunLoop:
    def __init__(
        self,
        *,
        project: str,
        tickets: Sequence[Ticket],
        jobs: JobStore,
        worktrees: Worktrees,
        runners: Mapping[Vendor, AgentRunner],
        gates: GateRunner,
        opener: PrOpener,
        reviewer: Reviewer,
        host: PrHost,
        ledger: Ledger,
        routing: Path,
        stop_file: Path | None = None,
        plan_usage: Callable[[Vendor], float | None] | None = None,
        journal_dir: Path | None = None,
    ) -> None:
        self.project = project
        self.tickets = tuple(tickets)
        self.jobs = jobs
        self.worktrees = worktrees
        self.runners = runners
        self.gates = gates
        self.opener = opener
        self.reviewer = reviewer
        self.host = host
        self.ledger = ledger
        self.journal_dir = journal_dir or ledger.path.with_suffix(".receipts")
        self.stop_file = stop_file
        self.plan_usage = plan_usage
        self.paused: set[Vendor] = set()
        by_id = {ticket.id: ticket for ticket in self.tickets}
        if len(by_id) != len(self.tickets):
            raise LoopConfigError("Duplicate ticket ID.")
        for story, error in dependency_errors(by_id):
            raise LoopConfigError(f"{story}: {error}")
        try:
            config = _config(routing)
            self.tiers = data.record(config["tiers"])
            roles = data.record(config["roles"])
            builder = data.record(roles["builder"])
            primary = data.string(builder["primary"])
            fallback = data.string(builder["fallback"])
            if not primary.startswith("T3/") or not fallback.startswith("T3/"):
                raise ValueError("Invalid builder tier.")
            self.builder_vendors = (Vendor(primary[3:]), Vendor(fallback[3:]))
            self.pause_at = 0.8
            spend = routing.with_name("spend.yaml")
            if spend.exists():
                limit = data.record(_config(spend)["ceiling"])[
                    "pause_lane_at_plan_usage"
                ]
                if type(limit) not in (int, float):
                    raise ValueError("Invalid spend limit.")
                self.pause_at = float(cast("float", limit))
                if not 0 < self.pause_at <= 0.8:
                    raise ValueError("Invalid spend limit.")
            for tier in ("T2", "T3", "T4"):
                for vendor in Vendor:
                    if not self._model(tier, vendor):
                        raise ValueError("Missing model.")
        except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
            raise LoopConfigError("Invalid routing or spend configuration.") from exc

    def _model(self, tier: str, vendor: Vendor) -> str:
        return data.string(data.record(self.tiers[tier])[vendor.value]).strip()

    def _usage(self, vendor: Vendor) -> float | None:
        return None if self.plan_usage is None else self.plan_usage(vendor)

    def _available(self, vendor: Vendor) -> bool:
        usage = self._usage(vendor)
        if usage is not None and usage >= self.pause_at:
            self.paused.add(vendor)
        return vendor in self.runners and vendor not in self.paused

    def _waiting(self, ticket: Ticket) -> str:
        flags: list[Flag] = []
        if not ticket.touches:
            flags.append(Flag.MISSING_TOUCHES)
        if ticket.risk is None:
            flags.append(Flag.MISSING_RISK)
        if ticket.size == Size.XL:
            flags.append(Flag.NEEDS_SPLIT)
        merged = {
            dep
            for dep in ticket.depends_on
            if (job := self.jobs.current(dep)) is not None and job.state == State.MERGED
        }
        if is_ready(ticket, tuple(flags), merged):
            return ""
        reasons = [flag.value.replace("_", " ") for flag in flags]
        reasons.extend(
            f"Dependency {dep} is not merged."
            for dep in ticket.depends_on
            if dep not in merged
        )
        return " ".join(reasons)

    def run(self) -> None:
        while self.step() is not None:
            pass

    def step(self) -> str | None:
        active = {job.story_id: job for job in self.jobs.unfinished()}
        if active.keys() - {ticket.id for ticket in self.tickets}:
            raise LoopConfigError("An unfinished job has no ticket.")
        for ticket in self.tickets:
            job = active.get(ticket.id)
            if job is None or job.state == State.READY:
                continue
            return ticket.id if self._story(ticket, job) else None
        if self.stop_file is not None and self.stop_file.exists():
            return None
        for ticket in self.tickets:
            job = active.get(ticket.id)
            if (
                job is not None
                and job.state == State.READY
                and not self._waiting(ticket)
            ):
                return ticket.id if self._story(ticket, job) else None
        for ticket in self.tickets:
            waiting = self._waiting(ticket)
            job = self.jobs.current(ticket.id)
            if job is None:
                job = self.jobs.advance(
                    ticket.id,
                    State.QUEUED,
                    reason=waiting or "Ticket is ready to queue.",
                )
            if waiting or job.state not in {State.QUEUED, State.READY}:
                continue
            if job.state == State.QUEUED:
                job = self._advance(job, State.READY, "Ticket readiness checks passed.")
            return ticket.id if self._story(ticket, job) else None
        return None

    def _advance(
        self, job: JobRecord, state: State, reason: str, **fields: object
    ) -> JobRecord:
        return self.jobs.advance(job.story_id, state, reason=reason, **fields)

    def _story(self, ticket: Ticket, job: JobRecord) -> bool:
        try:
            return self._drive(ticket, job)
        except LedgerError:
            raise
        except (OSError, RuntimeError, ValueError):
            current = self.jobs.current(ticket.id)
            if current is None:
                raise
            if current.state not in _RESTING:
                self._advance(
                    current, State.BLOCKED, f"Could not complete {current.state.value}."
                )
            return True

    def _drive(self, ticket: Ticket, job: JobRecord) -> bool:
        resumed = job.state in {State.BUILDING, State.WRITING_TESTS}
        if job.child_pid is not None and job.child_started is not None:
            stop_orphan(job.child_pid, job.child_started)
            job = self.jobs.note(ticket.id, child_pid=None, child_started=None)
        if job.state == State.READY:
            if job.attempt >= 4:
                self._advance(job, State.BLOCKED, "Builder attempt limit reached.")
                return True
            job = self._advance(
                job, State.PREPARING, job.reason.strip() or "Ticket is ready to start."
            )
        wt = self.worktrees.start(self.project, ticket.id, ticket.touches)
        if (
            wt.project != self.project
            or wt.story_id != ticket.id
            or wt.branch != f"story/{ticket.id}"
        ):
            raise LoopConfigError("Worktree does not match the assigned story branch.")
        if job.state == State.PREPARING:
            job = self._advance(
                job,
                State.WRITING_TESTS,
                f"Worktree is ready. {job.reason}".strip(),
                worktree=str(wt.path),
                base_sha=wt.base_sha,
                head_sha=job.head_sha or wt.base_sha,
            )
        if job.worktree != str(wt.path) or job.base_sha != wt.base_sha:
            raise LoopConfigError("The worktree differs from the recorded checkout.")
        while job.state not in _RESTING:
            head = job.head_sha
            if head is None:
                raise LoopConfigError("Missing recorded worktree head.")
            match job.state:
                case State.WRITING_TESTS | State.BUILDING:
                    job = self._edit(ticket, job, wt, head, resumed)
                    resumed = False
                case State.GATING:
                    path = self._report_path(ticket, job)
                    report = read_report(path)
                    if report is None and not path.exists():
                        report = self._gate(wt, head)
                        write_receipt(
                            path,
                            {"unavailable": True}
                            if report is None
                            else report_to_json(report),
                        )
                    green = (
                        report is not None
                        and report.passed
                        and not report.blocked_reasons
                        and all(result.is_green for result in report.results)
                    )
                    policy = report is not None and any(
                        r.gate in _POLICY_GATES and r.status == GateStatus.FAIL
                        for r in report.results
                    )
                    self._log(
                        LedgerRow(
                            story_id=ticket.id,
                            phase=ticket.phase,
                            role="gate",
                            tier="T0",
                            model="tools",
                            attempt=job.attempt,
                            result="pass" if green else "fail-qa",
                            escalated_to=""
                            if green or policy
                            else self._escalation(job),
                        )
                    )
                    if green and report is not None:
                        job = self._advance(
                            job, State.PUBLISHING, "Local gates passed."
                        )
                    else:
                        details = () if report is None else report.blocked_reasons
                        reason = redact(
                            "Local gates failed. " + " ".join(details)
                        ).strip()
                        job = (
                            self._advance(job, State.BLOCKED, reason)
                            if policy
                            else self._retry(job, reason)
                        )
                case State.PUBLISHING:
                    if not job.built_by:
                        raise LoopConfigError("No builder vendor recorded.")
                    report = read_report(self._report_path(ticket, job))
                    if (
                        report is None
                        or not report.passed
                        or report.blocked_reasons
                        or report.head_sha != head
                        or report.story_id != ticket.id
                        or report.base_sha != wt.base_sha
                        or worktree_head(wt) != head
                    ):
                        raise LoopConfigError(
                            "No passing report for the recorded head."
                        )
                    pr = self.opener.publish(ticket, wt, report)
                    if not self._matches(pr, wt, head):
                        raise LoopConfigError(
                            "The published PR differs from the gated head."
                        )
                    job = self._advance(
                        job, State.AWAITING_CI, "PR published.", pr=pr.ref
                    )
                case State.AWAITING_CI:
                    pr = self.host.find(wt.branch)
                    if (
                        pr is None
                        or pr.ref != job.pr
                        or not self._matches(pr, wt, head)
                    ):
                        raise LoopConfigError(
                            "The PR no longer matches the gated head."
                        )
                    status = self.host.ci(head)
                    if status == "pending":
                        return False
                    if status == "none" and self.project == "linnake":
                        return False
                    job = (
                        self._retry(job, "CI failed.")
                        if status == "failure"
                        else self._advance(
                            job,
                            State.REVIEWING,
                            "No CI is configured."
                            if status == "none"
                            else "CI passed.",
                        )
                    )
                case State.REVIEWING:
                    job = self._review(ticket, job, wt, head)
                case _:
                    raise LoopConfigError("Unexpected active job state.")
        return True

    def _receipt_path(self, ticket: Ticket, key: str) -> Path:
        digest = sha256(
            f"{self.project}/{ticket.phase}/{ticket.id}/{key}".encode()
        ).hexdigest()
        return self.journal_dir / f"{digest}.json"

    def _report_path(self, ticket: Ticket, job: JobRecord) -> Path:
        return self._receipt_path(ticket, f"gate/{job.attempt}/{job.head_sha}")

    def _gate(self, wt: Worktree, head: str) -> GateReport | None:
        if worktree_head(wt) != head:
            raise LoopConfigError("Worktree head differs from the recorded head.")
        try:
            report = self.gates.run(
                wt.path, base_sha=wt.base_sha, story_id=wt.story_id, stage="local"
            )
        except GateError:
            return None
        if (
            report.schema_version != 1
            or report.stage != "local"
            or report.head_sha != head
            or report.base_sha != wt.base_sha
            or report.story_id != wt.story_id
        ):
            return None
        return report

    def _tier(self, job: JobRecord) -> Literal["T3", "T4"]:
        retries = {
            record.attempt
            for record in self.jobs.history(job.story_id)
            if record.state == State.BUILDING
            and 1 < record.attempt <= job.attempt
            and record.reason != _KILLED
        }
        return "T4" if len(retries) >= 2 else "T3"

    def _escalation(self, job: JobRecord) -> str:
        if job.attempt == 4 or self._tier(job) != "T3":
            return ""
        return (
            "T4"
            if any(
                record.state == State.BUILDING
                and 1 < record.attempt <= job.attempt
                and record.reason != _KILLED
                for record in self.jobs.history(job.story_id)
            )
            else ""
        )

    def _retry(self, job: JobRecord, reason: str) -> JobRecord:
        state = State.BLOCKED if job.attempt >= 4 else State.BUILDING
        return self._advance(job, state, reason, child_pid=None, child_started=None)

    def _log(self, row: LedgerRow) -> None:
        try:
            key = (row.phase, row.story_id, row.role, str(row.attempt), row.model)
            if not any(
                tuple(
                    item[name]
                    for name in ("phase", "story_id", "role", "attempt", "model")
                )
                == key
                for item in self.ledger.rows()
            ):
                self.ledger.append(row)
        except (OSError, ValueError) as exc:
            raise LedgerError("Could not append to the spend log.") from exc

    def _edit(
        self, ticket: Ticket, job: JobRecord, wt: Worktree, head: str, resumed: bool
    ) -> JobRecord:
        writing = job.state == State.WRITING_TESTS
        role: Literal["test_writer", "builder"] = (
            "test_writer" if writing else "builder"
        )
        tier: Literal["T2", "T3", "T4"] = "T2" if writing else self._tier(job)
        attempt = job.attempt + int(writing)
        entry = job
        history = self.jobs.history(job.story_id)
        for record in reversed(history):
            if (
                record.state != job.state
                or record.attempt != job.attempt
                or record.reason != job.reason
            ):
                break
            entry = record
        path = self._receipt_path(ticket, f"{entry.seq}/{role}")
        receipt = read_receipt(path)
        issued_path = path.with_suffix(".issued.json")
        issued = read_receipt(issued_path)
        if receipt is not None:
            outcome = EditReceipt(
                LedgerRow(**cast("dict[str, Any]", receipt["row"])),
                RunStatus(cast("str", receipt["status"])),
                data.string(receipt["head"]),
                receipt["committed"] is True,
                Vendor(data.string(receipt["vendor"])),
                receipt["killed"] is True,
            )
        else:
            vendors = (Vendor.CLAUDE, Vendor.CODEX) if writing else self.builder_vendors
            interrupted = resumed and not writing and issued is not None
            vendor = (
                Vendor(data.string(issued["vendor"]))
                if interrupted and issued is not None
                else next((v for v in vendors if self._available(v)), None)
            )
            if vendor is None:
                return self._advance(
                    job, State.BLOCKED, "Claude and Codex lanes are unavailable."
                )
            effort = (
                data.string(data.record(self.tiers[tier]).get("codex_reasoning"))
                if tier == "T4" and vendor == Vendor.CODEX
                else None
            )
            spec = AgentSpec(
                vendor=vendor,
                role=role,
                tier=tier,
                model=self._model(tier, vendor),
                effort=effort,
                timeout_s=600 if writing else 5400,
                mode="edit",
                attempt=attempt,
            )
            if (
                writing
                and issued is None
                and any(r.state == State.BLOCKED for r in history)
            ):
                try:
                    head = unblocked_head(wt, head)
                except WorktreeError as exc:
                    return self._advance(job, State.BLOCKED, str(exc))
                if head != job.head_sha:
                    job = self.jobs.note(ticket.id, head_sha=head)
            else:
                reset(wt, head)
            if interrupted:
                outcome = self._outcome(ticket, job, spec, head, None, killed=True)
            else:
                prompt = (
                    f"Story {ticket.id}\n{ticket.story}\n"
                    + "\n".join(ticket.acceptance_criteria)
                    + f"\nAllowed paths: {', '.join(ticket.touches)}\n"
                    + f"Previous step feedback: {job.reason}"
                )
                write_receipt(issued_path, {"vendor": vendor.value})
                try:
                    result = self.runners[vendor].run(spec, wt, prompt)
                except AgentError:
                    result = None
                outcome = self._outcome(ticket, job, spec, head, result)
                if outcome.row.result == "pass" and worktree_head(wt) != outcome.head:
                    raise LoopConfigError(
                        "Runner result differs from the worktree head."
                    )
            write_receipt(path, asdict(outcome))
        self._log(outcome.row)
        current = self.jobs.current(ticket.id)
        if current is not None and current.state is State.BLOCKED:
            return current
        if outcome.status == RunStatus.POLICY_VIOLATION:
            return self._advance(
                job,
                State.BLOCKED,
                "Agent policy violation.",
                child_pid=None,
                child_started=None,
            )
        if outcome.status == RunStatus.RATE_LIMITED:
            self.paused.add(outcome.vendor)
            if receipt is not None:
                return self._advance(
                    job,
                    State.BLOCKED,
                    f"Recovered a rate limit from the {outcome.vendor.value} lane.",
                    child_pid=None,
                    child_started=None,
                )
        if outcome.row.result == "pass":
            built_by = set(job.built_by)
            if not writing and outcome.committed:
                built_by.add(outcome.vendor.value)
            return self._advance(
                job,
                State.BUILDING if writing else State.GATING,
                f"Test writer finished. {job.reason}".strip()
                if writing
                else "Builder finished.",
                head_sha=outcome.head,
                built_by=tuple(sorted(built_by)),
                child_pid=None,
                child_started=None,
            )
        if writing:
            if (
                outcome.status == RunStatus.RATE_LIMITED
                and job.reason != _WRITER_PAUSED
                and self._available(_OTHER[outcome.vendor])
            ):
                return self._advance(
                    job,
                    State.WRITING_TESTS,
                    _WRITER_PAUSED,
                    child_pid=None,
                    child_started=None,
                )
            return self._advance(
                job,
                State.BLOCKED,
                "Test writer failed.",
                child_pid=None,
                child_started=None,
            )
        if outcome.killed:
            return self._retry(job, _KILLED)
        reason = (
            "Builder made no change."
            if outcome.status == RunStatus.NO_CHANGE
            else _BUILD_FAILURE
        )
        return self._retry(job, reason)

    def _outcome(
        self,
        ticket: Ticket,
        job: JobRecord,
        spec: AgentSpec,
        head: str,
        result: RunResult | None,
        *,
        killed: bool = False,
    ) -> EditReceipt:
        status = RunStatus.AGENT_ERROR if result is None else result.status
        if result is not None and result.violations:
            status = RunStatus.POLICY_VIOLATION
        passed = status == RunStatus.OK or (
            status == RunStatus.NO_CHANGE and spec.role == "test_writer"
        )
        if result is not None and (result.spec != spec or result.story_id != ticket.id):
            status, passed = RunStatus.POLICY_VIOLATION, False
        usage = self._usage(spec.vendor)
        return EditReceipt(
            LedgerRow(
                story_id=ticket.id,
                phase=ticket.phase,
                role=spec.role,
                tier=spec.tier,
                model=spec.model,
                attempt=spec.attempt,
                result="pass" if passed else "error",
                minutes=0 if result is None else result.minutes,
                tokens_in=None if result is None else result.tokens_in,
                tokens_out=None if result is None else result.tokens_out,
                plan_usage_pct_after=None if usage is None else usage * 100,
                escalated_to=self._escalation(job)
                if not passed
                and not killed
                and spec.role == "builder"
                and status != RunStatus.POLICY_VIOLATION
                else "",
            ),
            status,
            result.head_sha if passed and result is not None else head,
            bool(result is not None and result.commits),
            spec.vendor,
            killed,
        )

    @staticmethod
    def _matches(pr: PullRequest, wt: Worktree, head: str) -> bool:
        return (
            pr.state == "open"
            and pr.head_branch == wt.branch
            and pr.base_branch == wt.base_ref
            and pr.head_sha == head
        )

    def _review(
        self, ticket: Ticket, job: JobRecord, wt: Worktree, head: str
    ) -> JobRecord:
        pr = self.host.find(wt.branch)
        if (
            pr is None
            or pr.ref != job.pr
            or not self._matches(pr, wt, head)
            or worktree_head(wt) != head
        ):
            return self._advance(
                job, State.BLOCKED, "PR head does not match the gated worktree."
            )
        report = read_report(self._report_path(ticket, job))
        if (
            report is None
            or report.head_sha != head
            or report.story_id != ticket.id
            or not report.passed
        ):
            return self._advance(
                job, State.BLOCKED, "No passing gate report for the reviewed head."
            )
        built_by = frozenset(Vendor(v) for v in job.built_by)
        if not built_by:
            return self._advance(job, State.BLOCKED, "No builder vendor recorded.")
        needed = {_OTHER[v] for v in built_by}
        tier = "T4" if ticket.risk == Risk.HIGH else "T3"
        markers = {v: f"grithstow:verdict:{v.value}:{head}" for v in needed}
        path = self._receipt_path(ticket, f"review/{job.attempt}/{head}")
        receipt = read_receipt(path)
        if receipt is None:
            for vendor in sorted(needed):
                if not self._available(vendor):
                    return self._advance(
                        job,
                        State.BLOCKED,
                        f"Required {vendor.value} reviewer lane is unavailable.",
                    )
            for _ in range(2):
                reset(wt, head, for_review=True)
                try:
                    verdicts = self.reviewer.review(
                        ticket, wt, pr, built_by, gates=report
                    )
                except ReviewError:
                    for vendor in sorted(needed):
                        self._review_log(ticket, job, tier, vendor, "error")
                    current = self.jobs.current(ticket.id)
                    if current is not None and current.state == State.BLOCKED:
                        return current
                    return self._advance(job, State.BLOCKED, "Reviewer failed.")
                current = self.jobs.current(ticket.id)
                if current is not None and current.state is State.BLOCKED:
                    return current
                if self._valid_verdicts(ticket, head, tier, needed, verdicts):
                    break
            else:
                for vendor in sorted(needed):
                    self._review_log(ticket, job, tier, vendor, "fail-review")
                return self._advance(
                    job, State.BLOCKED, "No valid verdict for the gated head."
                )
            saved: dict[Vendor, str] = {}
            for verdict in verdicts:
                findings = redact(" ".join(item.why for item in verdict.blocking))
                saved[verdict.reviewer] = verdict.verdict + (
                    "\n" + findings if findings else ""
                )
            write_receipt(path, {vendor.value: body for vendor, body in saved.items()})
        else:
            saved = {vendor: data.string(receipt[vendor.value]) for vendor in needed}
        if self.host.find(wt.branch) != pr or worktree_head(wt) != head:
            return self._advance(job, State.BLOCKED, "PR head changed during review.")
        comments = self.host.comments(pr)
        for vendor, body in sorted(saved.items()):
            marker = markers[vendor]
            if f"{marker}\n{body}" not in comments:
                self.host.comment(pr, marker, body)
        approved = all(body == "APPROVE" for body in saved.values())
        for vendor, body in sorted(saved.items()):
            self._review_log(
                ticket,
                job,
                tier,
                vendor,
                "pass" if body == "APPROVE" else "fail-review",
                "" if approved or body == "APPROVE" else self._escalation(job),
            )
        if approved:
            return self._advance(job, State.IN_QUEUE, "Required reviewers approved.")
        details = " ".join(body.partition("\n")[2] for body in saved.values())
        return self._retry(job, redact(f"Review requested changes. {details}").strip())

    def _valid_verdicts(
        self,
        ticket: Ticket,
        head: str,
        tier: str,
        needed: set[Vendor],
        verdicts: tuple[Verdict, ...],
    ) -> bool:
        return (
            len(verdicts) == len(needed)
            and {v.reviewer for v in verdicts} == needed
            and all(
                v.head_sha == head
                and v.story_id == ticket.id
                and v.model == self._model(tier, v.reviewer)
                and (
                    (
                        v.verdict == "APPROVE"
                        and not v.blocking
                        and all(c.ok for c in v.criteria)
                    )
                    or (v.verdict == "CHANGES" and bool(v.blocking))
                )
                and sorted(c.criterion for c in v.criteria)
                == sorted(ticket.acceptance_criteria)
                for v in verdicts
            )
        )

    def _review_log(
        self,
        ticket: Ticket,
        job: JobRecord,
        tier: str,
        vendor: Vendor,
        result: str,
        escalated_to: str = "",
    ) -> None:
        self._log(
            LedgerRow(
                story_id=ticket.id,
                phase=ticket.phase,
                role="reviewer",
                tier=tier,
                model=self._model(tier, vendor),
                attempt=job.attempt,
                result=result,
                escalated_to=escalated_to,
            )
        )
