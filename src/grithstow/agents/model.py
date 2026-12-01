from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol

from grithstow.worktrees import Worktree


class AgentError(RuntimeError):
    """The host could not safely complete an agent operation."""


class Vendor(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentSpec:
    vendor: Vendor
    role: Literal["test_writer", "builder", "reviewer"]
    tier: Literal["T2", "T3", "T4"]
    model: str
    effort: str | None
    timeout_s: int
    mode: Literal["edit", "read_only"]
    attempt: int


class RunStatus(StrEnum):
    OK = "ok"
    NO_CHANGE = "no_change"
    TIMEOUT = "timeout"
    AGENT_ERROR = "agent_error"
    RATE_LIMITED = "rate_limited"
    POLICY_VIOLATION = "policy_violation"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunResult:
    schema_version: int
    status: RunStatus
    spec: AgentSpec
    story_id: str
    base_sha: str
    head_sha: str
    commits: tuple[str, ...]
    changed_paths: tuple[str, ...]
    violations: tuple[str, ...]
    final_message: str
    transcript: Path
    transcript_sha256: str
    exit_code: int | None
    started_at: str
    minutes: float
    tokens_in: int | None
    tokens_out: int | None
    error: str | None


class AgentRunner(Protocol):
    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult: ...
