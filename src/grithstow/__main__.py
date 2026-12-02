import argparse
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from grithstow import agents
from grithstow.agents import (
    AgentRunner,
    AgentSpec,
    ClaudeRunner,
    RunResult,
    RunStatus,
    Vendor,
)
from grithstow.gates import GateReport
from grithstow.gates.runner import run_gates
from grithstow.jobs import FileJobStore, State
from grithstow.ledger import Ledger
from grithstow.loop import LoopConfigError, RunLoop
from grithstow.prs import (
    GhPrHost,
    LocalPrHost,
    PrHost,
    PullRequest,
    StoryPrOpener,
    data,
)
from grithstow.prs.model import CiState
from grithstow.prs.story import worktree_head
from grithstow.review import CrossVendorReviewer
from grithstow.tickets import YamlTicketStore
from grithstow.worktrees import GitWorktrees, Worktree
from grithstow.worktrees.config import gate_project_name, load_config


class _RunnerFactory(Protocol):
    def __call__(
        self,
        worktrees: GitWorktrees,
        *,
        state_dir: Path,
        forbidden_roots: Sequence[Path],
        job_store: FileJobStore,
    ) -> AgentRunner: ...


class _GitHubHost(GhPrHost):
    def ci(self, sha: str) -> CiState:
        status = super().ci(sha)
        return "pending" if status == "none" else status

    def story_head(self, wt: Worktree) -> str | None:
        ref = f"refs/heads/{wt.branch}"
        rows = data.array(
            data.parse(
                self._run(
                    ["api", f"repos/{self._repo}/git/matching-refs/heads/{wt.branch}"],
                    worktree=wt.path,
                )
            )
        )
        for raw in rows:
            row = data.record(raw)
            if row.get("ref") == ref:
                return data.string(data.record(row["object"])["sha"])
        return None


class _ReviewHost(GhPrHost):
    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        # RunLoop posts verdicts after validation and recovers them by marker.
        if not marker.startswith("<!-- grithstow:review:"):
            super().comment(pr, marker, body)


class _LocalReviewHost(LocalPrHost):
    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        # As with GitHub, RunLoop owns the review comments for CLI runs.
        if not marker.startswith("<!-- grithstow:review:"):
            super().comment(pr, marker, body)


@dataclass(frozen=True)
class _ReviewRunner:
    runner: AgentRunner
    paused: set[Vendor]

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        result = self.runner.run(agent, worktree, prompt)
        if result.status == RunStatus.RATE_LIMITED:
            self.paused.add(agent.vendor)
        return result


@dataclass(frozen=True)
class _Gates:
    root: Path
    project: str

    def run(
        self,
        worktree: Path,
        *,
        base_sha: str,
        story_id: str,
        stage: Literal["local", "ci"],
    ) -> GateReport:
        return run_gates(
            worktree,
            base=base_sha,
            story_id=story_id,
            stage=stage,
            project=self.project,
            factory_root=self.root,
        )


def _run(
    root: Path,
    project: str,
    tickets_path: Path,
    state: Path,
    stop: Path,
    plan: Mapping[Vendor, float | None],
    phase: str,
    *,
    local: bool = False,
) -> None:
    factory = load_config(root / "config" / "factory.yaml")
    if project not in factory.projects:
        raise LoopConfigError("The project is not configured.")
    if project != "grithstow_factory" and not local:
        raise LoopConfigError("Product projects require --pr-local.")
    configured = factory.projects[project]
    gate_project = gate_project_name(project)
    state = state.resolve()
    if any((parent / ".git").exists() for parent in (state, *state.parents)):
        raise LoopConfigError("The state directory must be outside Git checkouts.")
    codex: object = getattr(agents, "CodexRunner", None)
    if not callable(codex):
        raise LoopConfigError("The Codex adapter is unavailable in this checkout.")
    tickets = YamlTicketStore().load(tickets_path)
    worktrees = GitWorktrees(
        configured.repo,
        project=project,
        work_root=factory.work_root,
        base_ref=configured.base_ref,
    )
    routing = root / "config" / "routing.yaml"
    if not _is_phase(phase):
        raise LoopConfigError("Invalid phase name.")
    host: PrHost
    review_host: PrHost
    remote_sha: Callable[[Worktree], str | None]
    if local:
        folder = state / project / "prs"
        folder.mkdir(parents=True, exist_ok=True)
        host = LocalPrHost(folder)
        review_host = _LocalReviewHost(folder)
        ticket_url = tickets_path.resolve().as_uri()
        remote_sha = worktree_head
    else:
        if configured.github_repo is None:
            raise LoopConfigError("The project has no approved GitHub repository.")
        github = _GitHubHost(configured.github_repo)
        host = github
        review_host = _ReviewHost(configured.github_repo)
        ticket_url = f"https://github.com/{gate_project}/tree/{configured.base_ref}/backlog/tickets"
        remote_sha = github.story_head
    opener = StoryPrOpener(
        worktrees, host, ticket_url=ticket_url, remote_sha=remote_sha
    )
    # Each invocation uses the spend ledger for the selected phase.
    tickets = tuple(ticket for ticket in tickets if ticket.phase == phase)
    with FileJobStore(state, project) as jobs:
        forbidden = (configured.repo.resolve().parent,)
        runners: dict[Vendor, AgentRunner] = {
            Vendor.CLAUDE: ClaudeRunner(
                worktrees, state_dir=state, forbidden_roots=forbidden, job_store=jobs
            ),
            Vendor.CODEX: cast("_RunnerFactory", codex)(
                worktrees, state_dir=state, forbidden_roots=forbidden, job_store=jobs
            ),
        }
        paused: set[Vendor] = set()

        def plan_usage(vendor: Vendor) -> float | None:
            return 1.0 if vendor in paused else plan.get(vendor)

        reviewer = CrossVendorReviewer(
            runners={
                vendor: _ReviewRunner(runner, paused)
                for vendor, runner in runners.items()
            },
            host=review_host,
            store=jobs,
            routing=routing,
        )
        loop = RunLoop(
            project=project,
            tickets=tickets,
            jobs=jobs,
            worktrees=worktrees,
            runners=runners,
            gates=_Gates(root, gate_project),
            opener=opener,
            reviewer=reviewer,
            host=host,
            ledger=Ledger(root / "ledger" / f"spend-{phase}.csv"),
            routing=routing,
            stop_file=stop,
            plan_usage=plan_usage,
            journal_dir=state / project / "receipts",
        )
        loop.run()
        while not local and any(
            job.state == State.AWAITING_CI for job in jobs.unfinished()
        ):
            time.sleep(15)
            loop.run()


def _is_phase(phase: str) -> bool:
    return phase.startswith("P") and phase[1:].isascii() and phase[1:].isdigit()


def _fraction(value: str) -> float:
    fraction = float(value)
    if not 0 <= fraction <= 1:
        raise argparse.ArgumentTypeError("Usage must be between 0 and 1.")
    return fraction


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Run one Grithstow story at a time.")
    parser.add_argument("--project", default="grithstow_factory")
    parser.add_argument("--phase", default="P1")
    parser.add_argument("--tickets", type=Path, required=True)
    parser.add_argument(
        "--pr-local", action="store_true", help="Store PRs locally and skip remote CI."
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ["GRITHSTOW_STATE"])
        if "GRITHSTOW_STATE" in os.environ
        else None,
    )
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--claude-usage", type=_fraction)
    parser.add_argument("--codex-usage", type=_fraction)
    args = parser.parse_args()
    state = cast("Path | None", args.state_dir)
    if state is None:
        parser.error("--state-dir or GRITHSTOW_STATE is required")
    stop = cast("Path | None", args.stop_file) or state / "stop"
    try:
        _run(
            root,
            cast("str", args.project),
            cast("Path", args.tickets),
            state,
            stop,
            {
                Vendor.CLAUDE: cast("float | None", args.claude_usage),
                Vendor.CODEX: cast("float | None", args.codex_usage),
            },
            cast("str", args.phase),
            local=cast("bool", args.pr_local),
        )
    except LoopConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Could not run Grithstow safely. {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
