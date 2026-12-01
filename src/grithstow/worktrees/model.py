from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class WorktreeError(RuntimeError):
    """A worktree operation was refused or failed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Worktree:
    project: str
    story_id: str
    path: Path
    branch: str
    base_ref: str
    base_sha: str
    touches: tuple[str, ...]


class Worktrees(Protocol):
    def start(
        self, project: str, story_id: str, touches: tuple[str, ...]
    ) -> Worktree: ...

    def finish(self, wt: Worktree) -> None: ...

    def commit(self, wt: Worktree, message: str, paths: tuple[str, ...]) -> str: ...

    def push(self, wt: Worktree) -> None: ...
