"""S0-4 criterion 8: a crash between start steps is repaired or refused, never destructive.

The three crash states are made by hand from a normal start, finish and branch steps.
For each, start must either repair the state (and then the worktree is registered at the
story's path on story/<id>) or raise WorktreeError with a message. Either way, unknown
content survives and an existing story branch keeps its commits.
"""

from __future__ import annotations

from pathlib import Path

from worktree_support import (
    Env,
    branch_exists,
    commit_file,
    git,
    ref_sha,
    registered,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError


def attempt_start(env: Env) -> Worktree | WorktreeError:
    """Start the story; a refusal is returned, with its message checked to be plain text."""
    try:
        return env.start()
    except WorktreeError as refusal:
        if not str(refusal).strip():
            raise AssertionError("a refusal needs a plain-English message") from refusal
        return refusal


def assert_repaired_or_refused(
    env: Env, outcome: Worktree | WorktreeError, path: Path
) -> None:
    if isinstance(outcome, WorktreeError):
        return
    assert outcome.path.resolve() == path.resolve()
    assert outcome.branch == "story/S0-4"
    assert path.resolve() in registered(env.repo)
    assert branch_exists(env.repo, "story/S0-4")


def test_an_unregistered_folder_with_unknown_files_and_no_branch_is_never_deleted(
    env: Env,
) -> None:
    wt = env.start()
    env.gw().finish(wt)  # removes the folder and its registration; keeps the branch
    git(env.repo, "branch", "-D", "story/S0-4")
    precious = write(wt.path / "precious.txt", "do not delete\n")

    outcome = attempt_start(env)

    assert precious.read_text(encoding="utf-8") == "do not delete\n"
    assert_repaired_or_refused(env, outcome, wt.path)


def test_an_unregistered_folder_beside_a_branch_keeps_the_branch_and_the_files(
    env: Env,
) -> None:
    wt = env.start()
    sha = commit_file(wt.path, "src/app/a.py", "a = 1\n", "S0-4: add a")
    env.gw().finish(wt)
    precious = write(wt.path / "precious.txt", "do not delete\n")

    outcome = attempt_start(env)

    assert precious.read_text(encoding="utf-8") == "do not delete\n"
    assert ref_sha(env.repo, "story/S0-4") == sha
    assert_repaired_or_refused(env, outcome, wt.path)


def test_a_branch_without_a_folder_keeps_its_commits(env: Env) -> None:
    wt = env.start()
    sha = commit_file(wt.path, "src/app/a.py", "a = 1\n", "S0-4: add a")
    env.gw().finish(wt)
    assert not wt.path.exists()

    outcome = attempt_start(env)

    assert ref_sha(env.repo, "story/S0-4") == sha
    assert_repaired_or_refused(env, outcome, wt.path)
