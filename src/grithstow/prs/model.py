from dataclasses import dataclass
from typing import Literal, Protocol

from grithstow.gates import GateReport
from grithstow.tickets import Ticket
from grithstow.worktrees import Worktree

CiState = Literal["none", "pending", "success", "failure"]
PrState = Literal["open", "merged", "closed"]


class PrError(RuntimeError):
    """A PR operation was refused or could not complete."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PullRequest:
    ref: str
    head_branch: str
    base_branch: str
    head_sha: str
    draft: bool
    state: PrState


class PrHost(Protocol):
    def find(self, head_branch: str) -> PullRequest | None: ...
    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest: ...
    def update(self, pr: PullRequest, *, body: str) -> None: ...
    def comment(self, pr: PullRequest, marker: str, body: str) -> None: ...
    def comments(self, pr: PullRequest) -> tuple[str, ...]: ...
    def ci(self, sha: str) -> CiState: ...


class PrOpener(Protocol):
    def publish(
        self, ticket: Ticket, wt: Worktree, gates: GateReport
    ) -> PullRequest: ...
