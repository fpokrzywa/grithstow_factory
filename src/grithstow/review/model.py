from dataclasses import dataclass
from typing import Literal, Protocol

from grithstow.agents import RunResult, Vendor
from grithstow.prs import PullRequest
from grithstow.tickets import Ticket
from grithstow.worktrees import Worktree


class ReviewError(Exception):
    pass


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


class Reviewer(Protocol):
    def review(
        self, ticket: Ticket, wt: Worktree, pr: PullRequest, built_by: frozenset[Vendor]
    ) -> tuple[Verdict, ...]: ...

    def parse(self, result: RunResult, *, nonce: str, head_sha: str) -> Verdict: ...
