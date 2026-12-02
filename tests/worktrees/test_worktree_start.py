"""S0-4 criterion 1: each story gets its own worktree, branch and base; start is idempotent.

Acceptance: given two stories, when started, each has its own worktree. Starting a story
twice returns the same worktree and keeps uncommitted edits. sync runs once per new
worktree, with its path. Assumptions A1 to A7 are in worktree_support.py.
"""

from __future__ import annotations

from worktree_support import (
    BASE_REF,
    PROJECT,
    TOUCHES,
    Env,
    branch_exists,
    current_branch,
    porcelain_free,
    ref_sha,
    registered,
    registrations,
    write,
)


def test_two_stories_get_separate_folders_branches_and_bases(env: Env) -> None:
    first = env.start("S0-2")
    second = env.start("S0-3")

    assert first.path != second.path
    root = env.work_root.resolve()
    assert first.path.resolve().is_relative_to(root)
    assert second.path.resolve().is_relative_to(root)
    assert first.story_id == "S0-2"
    assert second.story_id == "S0-3"
    assert first.branch == "story/S0-2"
    assert second.branch == "story/S0-3"
    assert first.project == PROJECT
    assert second.project == PROJECT
    assert first.base_ref == BASE_REF
    assert first.base_sha == ref_sha(env.repo, BASE_REF) == env.checkout.base_sha
    assert second.base_sha == env.checkout.base_sha
    assert first.touches == TOUCHES
    assert second.touches == TOUCHES
    assert {first.path.resolve(), second.path.resolve()} <= registered(env.repo)
    assert current_branch(first.path) == "story/S0-2"
    assert current_branch(second.path) == "story/S0-3"
    assert branch_exists(env.repo, "story/S0-2")
    assert branch_exists(env.repo, "story/S0-3")


def test_an_edit_in_one_worktree_is_seen_in_neither_the_other_nor_the_main_checkout(
    env: Env,
) -> None:
    first = env.start("S0-2")
    second = env.start("S0-3")
    rel = "src/app/only-here.py"

    write(first.path / rel, "x = 1\n")

    assert (first.path / rel).is_file()
    assert not (second.path / rel).exists()
    assert not (env.repo / rel).exists()
    assert porcelain_free(second.path)
    assert porcelain_free(env.repo)
    assert current_branch(env.repo) == "main"


def test_starting_twice_returns_the_same_worktree_and_keeps_uncommitted_edits(
    env: Env,
) -> None:
    first = env.start()
    edit = first.path / "docs" / "notes.md"
    write(edit, "half-written\n")

    again = env.start()

    assert again.path.resolve() == first.path.resolve()
    assert again.branch == first.branch == "story/S0-4"
    assert again.base_sha == first.base_sha
    assert edit.read_text(encoding="utf-8") == "half-written\n"
    own = [path for path in registrations(env.repo) if path == first.path.resolve()]
    assert len(own) == 1, "start must not register the same folder twice"


def test_sync_runs_once_per_new_worktree_with_its_path(env: Env) -> None:
    first = env.start("S0-2")
    assert [path.resolve() for path in env.sync.calls] == [first.path.resolve()]

    env.start("S0-2")
    assert len(env.sync.calls) == 1, "a second start must not sync again"

    second = env.start("S0-3")
    assert [path.resolve() for path in env.sync.calls] == [
        first.path.resolve(),
        second.path.resolve(),
    ]
