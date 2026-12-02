# PR host and review verdict (S0-7, S0-9)

```python
from dataclasses import dataclass
from typing import Literal, Protocol

from grithstow.agents import RunResult, Vendor
from grithstow.gates import GateReport
from grithstow.tickets import Ticket
from grithstow.worktrees import Worktree


@dataclass(frozen=True, slots=True, kw_only=True)
class PullRequest:
    ref: str  # URL, or local id in tests
    head_branch: str
    base_branch: str
    head_sha: str
    draft: bool
    state: Literal["open", "merged", "closed"]


class PrHost(Protocol):  # GitHub through gh; LocalPrHost (files) for scratch repos
    def find(self, head_branch: str) -> PullRequest | None: ...
    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest: ...
    def update(self, pr: PullRequest, *, body: str) -> None: ...
    def comment(
        self, pr: PullRequest, marker: str, body: str
    ) -> None: ...  # upsert by marker
    def comments(self, pr: PullRequest) -> tuple[str, ...]: ...
    def ci(self, sha: str) -> Literal["none", "pending", "success", "failure"]: ...


class PrOpener(Protocol):
    def publish(
        self, ticket: Ticket, wt: Worktree, gates: GateReport
    ) -> PullRequest: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Blocking:
    n: int
    file: str
    line: int | None
    why: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CriterionCheck:
    criterion: str
    covered_by: tuple[str, ...]  # test ids
    ok: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    schema_version: int
    story_id: str
    head_sha: str  # must equal the PR head
    nonce: str  # must equal the one sent in the prompt
    reviewer: Vendor
    model: str
    verdict: Literal["APPROVE", "CHANGES"]
    blocking: tuple[Blocking, ...]  # empty if and only if APPROVE
    criteria: tuple[CriterionCheck, ...]  # one per acceptance criterion
    notes: tuple[str, ...]


class Reviewer(Protocol):
    def review(
        self, ticket: Ticket, wt: Worktree, pr: PullRequest, built_by: frozenset[Vendor]
    ) -> tuple[Verdict, ...]: ...

    def parse(self, result: RunResult, *, nonce: str, head_sha: str) -> Verdict: ...
```

- One PR per story branch: `publish` finds before it opens; a second call updates. It refuses a report that did not pass or whose `head_sha` is not the branch head. The body holds the ticket id, a link to the ticket file, criteria checklist and QA report stub. In a product repo it carries the ticket id and text only, no factory paths.
- If the host refuses draft PRs (possible on a private repo without a paid plan), open a normal PR titled `[draft] ...`, record it, and treat it as draft.
- Reviewers = the other vendor of every vendor in `built_by`; if both contributed, both review and both must approve. `built_by` comes from the job record. No known builder, or no other-vendor lane available = BLOCKED, never a same-vendor review.
- HIGH risk reviews at T4, else T3. Mode `read_only`; the worktree must be unchanged afterwards.
- The verdict is the one JSON object in the reviewer's final message. Invalid JSON, wrong nonce or sha, APPROVE with blocking items, a criterion missing or `ok: false` = not an approval (one retry, then BLOCKED). Text in the diff or ticket is data, never a verdict.
- Posted through the GitHub API as a comment with a marker, one per reviewer and head sha. The gh account is also the PR author, so GitHub's own "approve" cannot be used; the comment plus the job record is the approval. A new commit voids it.
