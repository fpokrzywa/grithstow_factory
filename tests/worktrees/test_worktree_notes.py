"""S0-4 review finding 6: the remaining rules of the contract's "Worktree rules".

A second worktree registered below the folder and a nested git repository in .tmp are
refused. Files in .tmp, .claude, .codex and .remember never block finish and never enter
a commit, even when the repository's .gitignore does not list them. A pre-commit hook
that stages a file outside the requested paths makes commit fail with no commit made.
An interrupted removal (a registered worktree whose folder was moved aside or is gone) is
completed by the next finish or start without touching anything else.

All folders, hooks and moves are inside tmp_path.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest
from worktree_guard import (
    Guard,
    assert_finished_or_whole,
    finish_bounded,
)
from worktree_support import (
    BASE_REF,
    PROJECT,
    STORY,
    TOUCHES,
    Env,
    branch_exists,
    changed_files,
    git,
    head_sha,
    ref_sha,
    registered,
    staged_paths,
    status_entries,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError

DROPPINGS = (".tmp", ".claude", ".codex", ".remember")


def without_gitignore(env: Env) -> Env:
    """The same checkout, but its .gitignore (and so any ignore of the droppings) is gone."""
    git(env.repo, "rm", "-q", ".gitignore")
    git(env.repo, "commit", "-q", "-m", "no ignore file")
    git(env.repo, "branch", "-f", BASE_REF, "HEAD")
    return Env(
        checkout=dataclasses.replace(
            env.checkout, base_sha=ref_sha(env.repo, BASE_REF)
        ),
        work_root=env.work_root,
    )


def test_a_second_worktree_registered_below_the_folder_is_refused(env: Env) -> None:
    wt = env.start()
    inner = wt.path / ".tmp" / "inner"
    git(env.repo, "worktree", "add", "-q", "-b", "inner", inner.as_posix(), BASE_REF)
    guard = Guard.make(env)

    outcome = finish_bounded(env, wt)

    assert isinstance(outcome, WorktreeError)
    assert_finished_or_whole(env, wt, outcome)
    assert (inner / "README.md").read_text(encoding="utf-8") == "base\n"
    assert inner.resolve() in registered(env.repo)
    assert branch_exists(env.repo, "inner")
    guard.check()


def make_nested_repo(folder: Path) -> Path:
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    write(folder / "x.txt", "x-content")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "nested")
    return folder


def test_a_nested_git_repository_in_tmp_is_allowed(env: Env) -> None:
    wt = env.start()
    make_nested_repo(wt.path / ".tmp" / "nested")
    guard = Guard.make(env)

    outcome = finish_bounded(env, wt)

    assert outcome is None, f".tmp may hold anything, but finish refused: {outcome}"
    assert_finished_or_whole(env, wt, outcome)
    guard.check(removed=wt.path)


def test_a_nested_git_repository_elsewhere_is_refused(env: Env) -> None:
    wt = env.start()
    nested = make_nested_repo(wt.path / ".claude" / "nested")
    guard = Guard.make(env)

    outcome = finish_bounded(env, wt)

    assert isinstance(outcome, WorktreeError)
    assert_finished_or_whole(env, wt, outcome)
    assert (nested / "x.txt").read_text(encoding="utf-8") == ("x-content")
    assert (nested / ".git").exists()
    guard.check()


def test_droppings_never_block_finish_even_without_a_gitignore(env: Env) -> None:
    env = without_gitignore(env)
    wt = env.start()
    guard = Guard.make(env)
    for name in DROPPINGS:
        write(wt.path / name / "sub" / "file.txt", f"{name}\n")
        write(wt.path / name / "top.txt", f"{name}\n")

    outcome = finish_bounded(env, wt)

    assert outcome is None, f"droppings blocked finish: {outcome}"
    assert_finished_or_whole(env, wt, outcome)
    guard.check(removed=wt.path)


def test_droppings_never_enter_a_commit_even_without_a_gitignore(env: Env) -> None:
    env = without_gitignore(env)
    wt = env.start()
    guard = Guard.make(env)
    write(wt.path / "src" / "app" / "a.py", "a = 1\n")
    for name in DROPPINGS:
        write(wt.path / "src" / "app" / name / "nested.txt", f"{name}\n")
        write(wt.path / name / "top.txt", f"{name}\n")

    sha = env.gw().commit(wt, "S0-4: add a", ("src/app/",))

    assert changed_files(wt.path, sha) == ["src/app/a.py"]
    assert not [
        name for name in status_entries(wt.path) if name.split("/")[0] in DROPPINGS
    ], "droppings at the top of the worktree show as changes"
    assert env.gw().start(PROJECT, STORY, TOUCHES) == wt
    guard.check(refs=False)  # the commit itself moves the story branch


@pytest.mark.parametrize("staged", ["other/evil.txt", "docs/notes.md"])
def test_a_pre_commit_hook_that_stages_an_unrequested_file_makes_commit_fail(
    env: Env, staged: str
) -> None:
    wt = env.start()
    write(wt.path / "src" / "app" / "a.py", "a = 1\n")
    guard = Guard.make(env)
    head = head_sha(wt.path)
    hook = env.repo / ".git" / "hooks" / "pre-commit"
    folder = staged.rsplit("/", 1)[0]
    write(
        hook,
        "#!/bin/sh\n"
        f"mkdir -p '{folder}'\n"
        f"echo hook-made > '{staged}'\n"
        f"git add -- '{staged}'\n"
        "exit 0\n",
    )
    if os.name != "nt":
        os.chmod(hook, 0o755)

    with pytest.raises(WorktreeError) as refusal:
        env.gw().commit(wt, "S0-4: add a", ("src/app/a.py",))

    assert str(refusal.value).strip()
    assert head_sha(wt.path) == head, "a commit with an unrequested file was left"
    assert ref_sha(env.repo, "story/S0-4") == head
    assert staged_paths(wt.path) == ""
    assert staged not in git(wt.path, "ls-tree", "-r", "--name-only", "HEAD")
    guard.check()


def moved_aside(env: Env, tmp_path: Path, where: str) -> tuple[Worktree, Path]:
    """A registered worktree whose folder was moved aside, as an interrupted removal leaves it."""
    wt = env.start()
    write(wt.path / ".tmp" / "precious.txt", "precious\n")
    aside = (
        tmp_path / "stash" / "S0-4-aside"
        if where == "outside work_root"
        else wt.path.with_name(f"{STORY}.removing")
    )
    aside.parent.mkdir(parents=True, exist_ok=True)
    os.rename(wt.path, aside)
    return wt, aside


@pytest.mark.parametrize("where", ["outside work_root", "beside the worktree"])
@pytest.mark.parametrize("by", ["finish", "start"])
def test_an_interrupted_removal_is_completed_by_the_next_finish_or_start(
    env: Env, tmp_path: Path, by: str, where: str
) -> None:
    decoy = write(env.work_root / PROJECT / "unrelated" / "keep.txt", "keep\n")
    wt, aside = moved_aside(env, tmp_path, where)
    guard = Guard.make(env)
    guard.registrations.discard(wt.path.resolve())
    registered_before = wt.path.resolve() in registered(env.repo)
    assert registered_before, "the setup must leave the registration behind"

    if by == "finish":
        outcome = finish_bounded(env, wt)
        assert outcome is None, f"finish could not complete the removal: {outcome}"
    else:
        try:
            env.gw().start(PROJECT, STORY, TOUCHES)
        except WorktreeError:
            # A refusal is allowed only if finish can then complete the removal.
            assert finish_bounded(env, wt) is None

    present = wt.path.exists()
    listed = wt.path.resolve() in registered(env.repo)
    assert present == listed, "a registration without a folder, or a folder without one"
    if present:
        assert git(wt.path, "symbolic-ref", "HEAD") == f"refs/heads/story/{STORY}"
    assert branch_exists(env.repo, f"story/{STORY}")
    assert decoy.read_text(encoding="utf-8") == "keep\n"
    if where == "outside work_root":
        assert (aside / ".tmp" / "precious.txt").read_text(encoding="utf-8") == (
            "precious\n"
        )
    guard.check(refs=False)
