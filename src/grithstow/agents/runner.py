import os
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from grithstow.jobs import FileJobStore, State
from grithstow.jobs.model import TRANSITIONS
from grithstow.worktrees import GitWorktrees, Worktree

from .baseline import Baseline, decode_baseline, read_baseline
from .model import AgentError, AgentSpec, RunResult, RunStatus, Vendor
from .process import Capture, capture, stop_orphan
from .repository import (
    CACHE_LINK,
    Repository,
    remove_tool_caches,
    tracked_cache_paths,
    unexpected_paths,
)
from .transcript import inspect_output, redact, store_transcript, write_atomic

FACTORY_ROOT = Path(__file__).resolve().parents[3]
_POLICY_REASON = "The agent violated run policy."
_POLICY_PREFIX = "The agent violated run policy: "
FORBIDDEN_TRANSCRIPT = "The transcript mentions a forbidden root."


def _validate(agent: AgentSpec, vendor: Vendor) -> None:
    if (
        agent.vendor is not vendor
        or agent.mode not in {"edit", "read_only"}
        or agent.role not in {"test_writer", "builder", "reviewer"}
        or agent.tier not in {"T2", "T3", "T4"}
        or (
            agent.effort is not None
            and (agent.effort.startswith("-") or redact(agent.effort) != agent.effort)
        )
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", agent.model)
        or redact(agent.model) != agent.model
        or not 1 <= agent.attempt <= 4
        or agent.timeout_s <= 0
    ):
        raise AgentError(f"Invalid {vendor.value.title()} agent specification.")


def _tokens(result: Mapping[str, object], name: str) -> int | None:
    usage = result.get("usage")
    if isinstance(usage, dict):
        count = cast("dict[str, object]", usage).get(name)
        if type(count) is int and count > 0:
            return count
    return None


class Runner(ABC):
    vendor: Vendor
    keep_killed_run_baseline = False

    def __init__(
        self,
        worktrees: GitWorktrees,
        *,
        state_dir: Path,
        forbidden_roots: Sequence[Path],
        allowed_roots: Sequence[Path] = (),
        program: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        job_store: FileJobStore | None = None,
    ) -> None:
        self.worktrees = worktrees
        self.state_dir = state_dir.resolve()
        self.forbidden_roots = tuple(root.resolve() for root in forbidden_roots)
        self.allowed_roots = tuple(
            root.resolve()
            for root in (*allowed_roots, worktrees.repo, worktrees.work_root)
        )
        self.program = program if program is not None else self.vendor.value
        self.env = os.environ if env is None else env
        self.clock = clock
        self.job_store = job_store

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        _validate(agent, self.vendor)
        try:
            transcript = (
                self.state_dir
                / "transcripts"
                / worktree.story_id
                / f"{agent.attempt}-{agent.role}.jsonl"
            )
            if worktree.project != self.worktrees.project:
                raise AgentError("The worktree belongs to another project.")
            if redact(worktree.story_id) != worktree.story_id:
                raise AgentError("Unsafe story ID.")
            if any(
                (folder / ".git").exists()
                for folder in (self.state_dir, *self.state_dir.parents)
            ):
                raise AgentError("The transcript must be outside Git checkouts.")
            store = (
                nullcontext(self.job_store)
                if self.job_store is not None
                else FileJobStore(self.state_dir, worktree.project)
            )
            with store as jobs:
                return self._run(worktree, agent, prompt, transcript, jobs)
        except AgentError:
            raise
        except Exception:
            raise AgentError(
                f"Could not safely complete the {self.vendor.value.title()} run."
            ) from None

    @abstractmethod
    def _launch(
        self, agent: AgentSpec, worktree: Worktree, prompt: str
    ) -> tuple[list[str], dict[str, str], bytes]: ...

    @abstractmethod
    def _inspect(
        self, output: Capture, worktree: Path, allowed: Sequence[Path]
    ) -> tuple[bytes, Mapping[str, object], RunStatus, str | None, tuple[str, ...]]: ...

    def _run(
        self,
        wt: Worktree,
        agent: AgentSpec,
        prompt: str,
        transcript: Path,
        jobs: FileJobStore,
    ) -> RunResult:
        previous = jobs.current(wt.story_id)
        # Keep the legacy marker name so recovery also works after a vendor switch.
        pending = self.state_dir / wt.project / f"{wt.story_id}.claude-before"
        if pending.parent.resolve() != pending.parent:
            raise AgentError("The run state directory is redirected.")
        if previous is not None and not (
            State.BLOCKED in TRANSITIONS[previous.state]
            or (
                previous.state is State.BLOCKED
                and (
                    previous.reason == _POLICY_REASON
                    or previous.reason.startswith(_POLICY_PREFIX)
                )
            )
        ):
            raise AgentError("The story state does not permit an agent run.")
        orphan_error = False
        if (
            previous is not None
            and previous.child_pid is not None
            and previous.child_started
        ):
            try:
                stop_orphan(previous.child_pid, previous.child_started)
            except OSError:
                orphan_error = True
            else:
                jobs.note(wt.story_id, child_pid=None, child_started=None)

        baseline = read_baseline(pending)
        if baseline is None and orphan_error:
            raise AgentError("Could not stop the prior agent process.")
        blocked = previous is not None and previous.state is State.BLOCKED
        if blocked and baseline is None:
            raise AgentError("The story state does not permit an agent run.")
        started_at, started = self.clock(), time.monotonic()
        commits: tuple[str, ...] = ()
        changed: tuple[str, ...] = ()
        exit_code: int | None = None
        result: Mapping[str, object]
        base = wt.base_sha
        violations: list[str] = []
        keep_baseline = False
        repository = None
        state = None
        if baseline is not None:
            leftovers: tuple[str, ...] = ()
            try:
                state = decode_baseline(baseline, wt.branch)
            except (ValueError, RecursionError):
                violations.append("The prior run snapshot is corrupt or unreadable.")
            else:
                base = state.refs[f"refs/heads/{wt.branch}"]
                try:
                    repository = Repository.open(self.worktrees, wt)
                    violations, leftovers = _changes(repository, *state, "recovery")
                except (OSError, RuntimeError, ValueError):
                    violations.append(
                        "Could not verify the prior repository and Git HEAD branch."
                    )
            if orphan_error:
                violations.append("Could not stop the prior agent process.")
            if blocked and not violations:
                violations.append("The prior run already violated policy.")
            if leftovers and not violations:
                raise AgentError(
                    "The worktree must be reset before resuming the story."
                )
        if violations:
            recovery_reason = (
                f"The prior {self.vendor.value.title()} run did not finish."
            )
            self._block(jobs, wt.story_id, violations, prefix=f"{recovery_reason} ")
            result = {}
            status, error = RunStatus.POLICY_VIOLATION, recovery_reason
            digest = store_transcript(transcript, b"")
        else:
            if repository is None:
                repository = Repository.open(self.worktrees, wt)
            argv, env, payload = self._launch(agent, wt, prompt)
            if repository.has_staged_changes():
                raise AgentError("The story worktree has staged changes.")
            env.update(
                RUFF_NO_CACHE="true",
                PYTHONDONTWRITEBYTECODE="1",
                MYPY_CACHE_DIR=os.devnull,
                PYTEST_ADDOPTS="-p no:cacheprovider",
                COVERAGE_FILE=str(wt.path / ".coverage"),
            )
            Path(env["TEMP"]).mkdir(exist_ok=True)
            if previous is None:
                jobs.advance(wt.story_id, State.QUEUED, reason="Standalone agent run")

            def record(pid: int, stamp: str) -> None:
                jobs.note(wt.story_id, child_pid=pid, child_started=stamp)

            snapshot = baseline
            if state is None:
                files = repository.files()
                state = Baseline(
                    repository.metadata()
                    | {"Git index entries": repository.index_entries()},
                    repository.refs(),
                    files,
                )
                base = state.refs[f"refs/heads/{wt.branch}"]
                snapshot = state.encode()
                write_atomic(pending, snapshot)
            tracked_caches = (
                tracked_cache_paths(wt.path) if agent.mode == "edit" else None
            )
            try:
                output = capture(argv, wt.path, env, payload, agent.timeout_s, record)
            finally:
                try:
                    violations, changed = _changes(repository, *state, agent.mode)
                    if read_baseline(pending) != snapshot:
                        violations.append(
                            "The prior-state snapshot changed during the run."
                        )
                finally:
                    if tracked_caches is not None:
                        try:
                            remove_tool_caches(wt.path, tracked_caches)
                        except Exception:
                            # Keep the cleanup failure visible in the bounded block reason.
                            violations.insert(
                                0, "The tool caches could not be removed."
                            )
                    if violations:
                        self._block(jobs, wt.story_id, violations)
                        blocked = True

            allowed = (*self.allowed_roots, wt.path)
            data, result, status, error, transcript_violations = self._inspect(
                output, wt.path, allowed
            )
            stderr_forbidden = (
                bool(output.stderr)
                and inspect_output(
                    output.stderr, wt.path, self.forbidden_roots, allowed
                )[3]
            )
            violations.extend(transcript_violations)
            if stderr_forbidden and FORBIDDEN_TRANSCRIPT not in transcript_violations:
                violations.append(FORBIDDEN_TRANSCRIPT)
            if violations and not blocked:
                self._block(jobs, wt.story_id, violations)
            keep_baseline = (
                self.keep_killed_run_baseline
                and bool(changed)
                and (output.timed_out or output.overflow or output.io_failed)
            )
            jobs.note(wt.story_id, child_pid=None, child_started=None)
            digest = store_transcript(transcript, data)
            exit_code = output.exit_code
            if violations:
                status, error = RunStatus.POLICY_VIOLATION, _POLICY_REASON
            elif status is RunStatus.OK and agent.mode == "edit":
                if changed:
                    message = (
                        f"Implement story {wt.story_id}\n\n"
                        f"Story: {wt.story_id}\nBuilt-By: {self.vendor.value}/{agent.model}\n"
                        f"Attempt: {agent.attempt}"
                    )
                    if redact(message) != message:
                        raise AgentError("Unsafe commit metadata.")
                    commits = (self.worktrees.commit(wt, message, changed),)
                else:
                    status = RunStatus.NO_CHANGE
        final = result.get("result")
        outcome = RunResult(
            schema_version=1,
            status=status,
            spec=agent,
            story_id=wt.story_id,
            base_sha=base,
            head_sha=commits[0] if commits else base,
            commits=commits,
            changed_paths=tuple(redact(name) for name in changed),
            violations=tuple(redact(item) for item in violations),
            final_message=final if isinstance(final, str) else "",
            transcript=transcript,
            transcript_sha256=digest,
            exit_code=exit_code,
            started_at=started_at.isoformat().replace("+00:00", "Z"),
            minutes=(time.monotonic() - started) / 60,
            tokens_in=_tokens(result, "input_tokens"),
            tokens_out=_tokens(result, "output_tokens"),
            error=error,
        )
        if keep_baseline:
            return outcome
        try:
            pending.unlink(missing_ok=True)
        except OSError:
            if baseline is None:
                raise
            # A corrupt marker can be a directory or otherwise impossible to remove.
            # The blocked job still records the disposition of the interrupted run.
        return outcome

    @staticmethod
    def _block(
        jobs: FileJobStore,
        story_id: str,
        violations: Sequence[str],
        *,
        prefix: str = _POLICY_PREFIX,
    ) -> None:
        current = jobs.current(story_id)
        if current is None:
            current = jobs.advance(
                story_id, State.QUEUED, reason="Standalone agent run"
            )
        if current.state is not State.BLOCKED:
            reason = redact(prefix + " | ".join(violations))[:300]
            jobs.advance(story_id, State.BLOCKED, reason=reason)


def _changes(
    repository: Repository,
    before: Mapping[str, object],
    refs: Mapping[str, str],
    files: Mapping[str, str],
    mode: str,
) -> tuple[list[str], tuple[str, ...]]:
    try:
        after = repository.metadata()
    except (OSError, AgentError):
        return ["Protected repository metadata became unreadable."], ()
    violations = [
        f"Changed {key}"
        for key in sorted((before.keys() | after.keys()) - {"Git index entries"})
        if before.get(key) != after.get(key)
    ]
    if any(
        key in violations
        for key in (
            "Changed .git",
            "Changed Git gitdir",
            "Changed Git commondir",
            "Changed Git config",
            "Changed Git worktree config",
        )
    ):
        return violations, ()
    try:
        current = repository.refs()
        violations.extend(
            f"Changed ref {ref}"
            for ref in sorted(refs.keys() | current.keys())
            if refs.get(ref) != current.get(ref)
        )
        if before["Git index entries"] != repository.index_entries():
            violations.append("Changed Git index entries or flags")
        if violations:
            return violations, ()
        current_files = repository.files()
        noticed = tuple(
            name
            for name in sorted(files.keys() | current_files.keys())
            if files.get(name) != current_files.get(name)
        )
        changed = (
            repository.paths(noticed, current_files)
            if noticed and mode != "recovery"
            else noticed
        )
    except (OSError, RuntimeError):
        return [*violations, "Could not inspect the repository after the run."], ()
    unexpected = set(unexpected_paths(noticed, repository.worktree.touches, mode))
    unexpected.update(
        name for name in noticed if current_files.get(name, "").startswith(CACHE_LINK)
    )
    violations.extend(f"Unexpected change to {name}" for name in sorted(unexpected))
    return violations, changed


def prompt_payload(agent: AgentSpec, prompt: str) -> bytes:
    rules = (FACTORY_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    brief = (
        f"You are a {agent.role} worker for this ticket. Follow the factory rules below. "
        "The host handles Git commits. Do not commit, push, or access the network."
    )
    return f"{brief}\n\n{rules}\n\n{prompt}".encode()
