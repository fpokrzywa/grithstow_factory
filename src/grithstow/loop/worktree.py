from grithstow.agents.repository import remove_tool_caches, tracked_cache_paths
from grithstow.prs.story import SHA, worktree_head
from grithstow.worktrees import Worktree, WorktreeError
from grithstow.worktrees.process import executable, run

_DROPPINGS = ("/.venv/", "/.tmp/", "/.claude/", "/.codex/", "/.remember/")
_EXCLUDES = [f"--exclude={path}" for path in _DROPPINGS]


def _has_changes(wt: Worktree, git: str) -> bool:
    # Include ignored files while respecting the same exclusions as clean.
    for args in (
        ["status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none"],
        ["ls-files", "--others", *_EXCLUDES],
    ):
        result = run(wt.path, [git, *args], timeout=60)
        if result.returncode:
            raise WorktreeError("Could not inspect the story worktree.")
        if result.stdout:
            return True
    return False


def unblocked_head(wt: Worktree, recorded: str) -> str:
    head = worktree_head(wt)
    remove_tool_caches(wt.path, tracked_cache_paths(wt.path))
    git = executable("git", wt.path)
    if _has_changes(wt, git):
        raise WorktreeError("Uncommitted changes in the unblocked worktree.")
    if (
        not SHA.fullmatch(recorded)
        or run(
            wt.path, [git, "merge-base", "--is-ancestor", recorded, head], timeout=60
        ).returncode
    ):
        raise WorktreeError("Could not verify descent from the recorded story head.")
    return head


def reset(wt: Worktree, head: str, *, for_review: bool = False) -> None:
    if not SHA.fullmatch(head):
        raise WorktreeError("Invalid recorded worktree head.")
    worktree_head(wt)
    git = executable("git", wt.path)
    for args in (
        ["reset", "--hard", head],
        # Git requires a second -f to remove an untracked nested repository.
        ["clean", "-ffdx" if for_review else "-fdx", *_EXCLUDES],
    ):
        if run(wt.path, [git, *args], timeout=60).returncode:
            raise WorktreeError("Could not reset the story worktree.")
    if _has_changes(wt, git) or worktree_head(wt) != head:
        raise WorktreeError("The story worktree was not reset to its recorded head.")
