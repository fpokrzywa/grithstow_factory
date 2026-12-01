"""S0-4 review 4: early crashes in `git worktree add`, ignored files, scratch repositories, guards.

1. A crash early in `git worktree add` is prepared again by the next start, and finish
   works. The states are made by hand from a real `git worktree add`:
   a. registration with commondir, gitdir, locked ("initializing"), HEAD.lock and refs
      but no HEAD; the story folder holds only `.git`.
   b. registration holding only `locked`; the story folder exists and is empty.
   c. HEAD null or missing and no reflog, the folder missing or holding only `.git`,
      where the story branch already has commits (a second attempt) or the base moved
      before the resume. The branch and its commits must survive. The same for a
      failed sync with core.logAllRefUpdates=false on a reused branch.
   Controls: the same registration with a tracked file edited or an untracked file in
   the folder is refused and everything kept; a lock with another reason is refused.
2. Files that git ignores (src/x.egg-info/, __pycache__/ through .gitignore) left by a
   failed or killed sync are not work. Controls: an untracked file that is not
   ignored, and a tracked edit, are refused and kept.
3. Below `.tmp/` anything may lie: a scratch repository with its own linked worktree
   does not stop finish. Controls: a linked worktree of this repository inside the
   folder (also below .tmp), a `.git` pointer outside .tmp, and a pointer below .tmp
   whose gitdir resolves outside the same .tmp are refused and kept.
4. Guards: a tracked edit, and a staged-only edit of a tracked file, in an unfinished
   checkout are refused and kept.

Everything is under tmp_path. Deleting is done only inside tmp_path (the hand-made
crashes remove files of the test's own worktree there).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from worktree_guard import Guard, assert_finished_or_whole, finish_bounded, snapshot
from worktree_support import (
    BASE_REF,
    PROJECT,
    STORY,
    TOUCHES,
    Env,
    branch_exists,
    commit_file,
    git,
    git_raw,
    head_sha,
    ref_sha,
    registered,
    staged_paths,
    status_entries,
    write,
)

from grithstow.worktrees import GitWorktrees, Worktree, WorktreeError

BRANCH = f"story/{STORY}"
IGNORED = (
    "src/x.egg-info/PKG-INFO",
    "src/x.egg-info/top_level.txt",
    "__pycache__/m.cpython-312.pyc",
    "src/app/__pycache__/f0.cpython-312.pyc",
)
EDIT = "base\nthe person's edit\n"


class KilledError(BaseException):
    """Stands for a process that dies inside the sync and never returns."""


@dataclass
class FlakySync:
    """A sync that leaves files and then fails (or is killed) for the story only."""

    mode: str = "fail"
    leave: tuple[str, ...] = ()
    calls: list[Path] = field(default_factory=list[Path])

    def __call__(self, path: Path) -> None:
        self.calls.append(path)
        if path.name != STORY or self.mode == "ok":
            return
        for name in self.leave:
            write(path / name, "left by the sync\n")
        if self.mode == "kill":
            raise KilledError
        raise RuntimeError("the sync failed")

    def count(self, path: Path) -> int:
        return [item.resolve() for item in self.calls].count(path.resolve())


def seed(env: Env) -> None:
    write(env.repo / ".gitignore", ".venv/\n.tmp/\n*.egg-info/\n__pycache__/\n")
    write(env.repo / "src" / "app" / "f0.py", "x = 1\n")
    write(env.repo / "docs" / "notes.md", "notes\n")
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-q", "-m", "seed")
    git(env.repo, "branch", "-f", BASE_REF, "HEAD")


def flaky_gw(env: Env, sync: FlakySync) -> GitWorktrees:
    return GitWorktrees(
        env.repo,
        project=PROJECT,
        work_root=env.work_root,
        base_ref=BASE_REF,
        sync=sync,
        temp_roots=(),
    )


def story_path(env: Env) -> Path:
    return env.work_root / PROJECT / STORY


def story(env: Env, path: Path) -> Worktree:
    return Worktree(
        project=PROJECT,
        story_id=STORY,
        path=path,
        branch=BRANCH,
        base_ref=BASE_REF,
        base_sha=ref_sha(env.repo, BASE_REF),
        touches=TOUCHES,
    )


def registration_of(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--absolute-git-dir"))


def attempt(gw: GitWorktrees, env: Env, flow: str) -> None:
    if flow == "start":
        gw.start(PROJECT, STORY, TOUCHES)
    else:
        gw.finish(story(env, story_path(env)))


def prior_attempt(env: Env, tmp_path: Path, kind: str) -> str:
    """The story branch as an earlier attempt or a moved base leaves it; its tip, or ''."""
    if kind == "new branch":
        return ""
    if kind == "reused branch":
        folder = tmp_path / "prior"
        git(
            env.repo, "worktree", "add", "-q", "-b", BRANCH, folder.as_posix(), BASE_REF
        )
        commit_file(folder, "src/app/prior.py", "p = 1\n", "first attempt")
        git(env.repo, "worktree", "remove", "--force", folder.as_posix())
    else:
        git(env.repo, "branch", BRANCH, BASE_REF)
        folder = tmp_path / "advance"
        git(env.repo, "worktree", "add", "-q", "--detach", folder.as_posix(), BASE_REF)
        moved = commit_file(folder, "src/app/moved.py", "m = 1\n", "base moved")
        git(env.repo, "worktree", "remove", "--force", folder.as_posix())
        git(env.repo, "branch", "-f", BASE_REF, moved)
    return ref_sha(env.repo, BRANCH)


def clear_folder(path: Path, *, keep_pointer: bool) -> None:
    for item in path.iterdir():
        if keep_pointer and item.name == ".git":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()


def hand_made(env: Env, state: str, *, branch_made: bool) -> tuple[Path, Path]:
    """`git worktree add` by hand, then cut back to what a crash early in it leaves."""
    path = story_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    if branch_made:
        git(env.repo, "worktree", "add", "-q", "--", path.as_posix(), BRANCH)
    else:
        git(env.repo, "worktree", "add", "-q", "-b", BRANCH, path.as_posix(), BASE_REF)
    registration = registration_of(path)
    if state.startswith("b"):
        shutil.rmtree(registration)
        registration.mkdir()
        write(registration / "locked", "initializing")
        clear_folder(path, keep_pointer=False)
        return path, registration
    for name in ("index", "HEAD", "ORIG_HEAD"):
        (registration / name).unlink(missing_ok=True)
    shutil.rmtree(registration / "logs", ignore_errors=True)
    if state.startswith("a"):
        write(registration / "locked", "initializing")
        write(registration / "HEAD.lock", "")
        (registration / "refs").mkdir(exist_ok=True)
        clear_folder(path, keep_pointer=True)
    elif state.startswith("c1"):
        write(registration / "HEAD", "0" * 40 + "\n")
        shutil.rmtree(path)
    else:
        write(registration / "locked", "initializing")
        clear_folder(path, keep_pointer=True)
    return path, registration


def assert_prepared(
    env: Env,
    gw: GitWorktrees,
    wt: Worktree,
    sync: FlakySync,
    *,
    tip: str,
    syncs: int,
) -> None:
    """Complete, on its branch (kept at tip), synced, marked ready, and finishable."""
    assert wt.path.is_dir()
    assert wt.path.resolve() in registered(env.repo)
    assert git(wt.path, "symbolic-ref", "HEAD") == f"refs/heads/{BRANCH}"
    assert status_entries(wt.path) == {}
    assert git(wt.path, "ls-files", "--deleted") == ""
    assert (wt.path / "README.md").read_text(encoding="utf-8") == "base\n"
    assert wt.base_sha == ref_sha(env.repo, BASE_REF)
    if tip:
        assert ref_sha(env.repo, BRANCH) == tip
        assert head_sha(wt.path) == tip
    assert sync.count(wt.path) == syncs
    assert gw.start(PROJECT, STORY, TOUCHES) == wt
    assert sync.count(wt.path) == syncs, "a prepared worktree must not be synced again"
    gw.finish(wt)
    assert not wt.path.exists()
    assert wt.path.resolve() not in registered(env.repo)
    assert branch_exists(env.repo, BRANCH)
    if tip:
        assert ref_sha(env.repo, BRANCH) == tip


def assert_finished_and_branch_kept(
    env: Env, path: Path, registration: Path, tip: str
) -> None:
    assert not path.exists()
    assert path.resolve() not in registered(env.repo)
    assert not registration.exists()
    assert branch_exists(env.repo, BRANCH)
    if tip:
        assert ref_sha(env.repo, BRANCH) == tip


# 1. a crash early in `git worktree add`

CRASHES = [
    "a: no HEAD, locked initializing, HEAD.lock and refs, folder holds .git",
    "b: only locked, empty folder",
    "c1: HEAD null, no reflog, folder missing",
    "c2: HEAD missing, no reflog, folder holds .git",
]
BRANCHES = ["new branch", "reused branch", "base moved"]


@pytest.mark.parametrize("branch_kind", BRANCHES)
@pytest.mark.parametrize("state", CRASHES)
def test_start_prepares_a_worktree_again_after_an_early_crash_in_add(
    env: Env, tmp_path: Path, state: str, branch_kind: str
) -> None:
    seed(env)
    tip = prior_attempt(env, tmp_path, branch_kind)
    guard = Guard.make(env)
    path, _ = hand_made(env, state, branch_made=bool(tip))
    sync = FlakySync(mode="ok")
    gw = flaky_gw(env, sync)

    wt = gw.start(PROJECT, STORY, TOUCHES)

    assert wt.path.resolve() == path.resolve()
    assert_prepared(env, gw, wt, sync, tip=tip, syncs=1)
    if branch_kind == "reused branch":
        assert git(env.repo, "log", "--format=%s", BRANCH).splitlines()[0] == (
            "first attempt"
        )
    guard.check(refs=False)


@pytest.mark.parametrize("state", CRASHES)
def test_finish_removes_the_remains_of_an_early_crash_and_keeps_the_commits(
    env: Env, tmp_path: Path, state: str
) -> None:
    seed(env)
    tip = prior_attempt(env, tmp_path, "reused branch")
    guard = Guard.make(env)
    path, registration = hand_made(env, state, branch_made=True)
    gw = flaky_gw(env, FlakySync(mode="ok"))

    gw.finish(story(env, path))

    assert_finished_and_branch_kept(env, path, registration, tip)
    sync = FlakySync(mode="ok")
    again = flaky_gw(env, sync)
    wt = again.start(PROJECT, STORY, TOUCHES)
    assert_prepared(env, again, wt, sync, tip=tip, syncs=1)
    guard.check(refs=False, removed=path)


@pytest.mark.parametrize("flow", ["start", "finish"])
@pytest.mark.parametrize("branch_kind", ["new branch", "reused branch"])
def test_a_failed_sync_without_reflogs_is_prepared_again(
    env: Env, tmp_path: Path, branch_kind: str, flow: str
) -> None:
    seed(env)
    tip = prior_attempt(env, tmp_path, branch_kind)
    guard = Guard.make(env)
    git(env.repo, "config", "core.logAllRefUpdates", "false")
    sync = FlakySync()
    gw = flaky_gw(env, sync)
    path = story_path(env)
    with pytest.raises(WorktreeError):
        gw.start(PROJECT, STORY, TOUCHES)
    registration = registration_of(path)
    assert not (registration / "logs" / "HEAD").exists()
    sync.mode = "ok"

    if flow == "start":
        wt = gw.start(PROJECT, STORY, TOUCHES)
        assert_prepared(env, gw, wt, sync, tip=tip, syncs=2)
    else:
        gw.finish(story(env, path))
        assert_finished_and_branch_kept(env, path, registration, tip)
        wt = gw.start(PROJECT, STORY, TOUCHES)
        assert_prepared(env, gw, wt, sync, tip=tip, syncs=2)
    guard.check(refs=False, removed=path)


def work_in(path: Path, registration: Path, kind: str) -> None:
    if kind == "another lock reason":
        write(registration / "locked", "held by a person")
    elif kind == "a tracked edit":
        write(path / "README.md", EDIT)
    else:
        write(path / "notes.txt", "todo\n")


WORK = [
    (CRASHES[0], "another lock reason", "start"),
    (CRASHES[0], "another lock reason", "finish"),
    (CRASHES[0], "a tracked edit", "start"),
    (CRASHES[0], "a tracked edit", "finish"),
    (CRASHES[0], "an untracked file", "start"),
    (CRASHES[0], "an untracked file", "finish"),
    (CRASHES[1], "an untracked file", "start"),
    (CRASHES[1], "an untracked file", "finish"),
    (CRASHES[3], "another lock reason", "start"),
    (CRASHES[3], "a tracked edit", "start"),
    (CRASHES[3], "an untracked file", "start"),
]


@pytest.mark.parametrize(("state", "kind", "flow"), WORK)
def test_an_early_crash_with_work_in_the_folder_or_another_lock_is_refused_and_kept(
    env: Env, tmp_path: Path, state: str, kind: str, flow: str
) -> None:
    seed(env)
    tip = prior_attempt(env, tmp_path, "reused branch")
    guard = Guard.make(env)
    path, registration = hand_made(env, state, branch_made=True)
    work_in(path, registration, kind)
    before = snapshot(path)
    held = snapshot(registration)
    gw = flaky_gw(env, FlakySync(mode="ok"))

    with pytest.raises(WorktreeError) as refusal:
        attempt(gw, env, flow)

    assert str(refusal.value).strip()
    assert path.is_dir()
    assert snapshot(path) == before
    assert snapshot(registration) == held
    assert ref_sha(env.repo, BRANCH) == tip
    guard.check(refs=False)


# 2. files that git ignores are not work


def left_by_a_sync(
    env: Env, mode: str, leave: tuple[str, ...]
) -> tuple[GitWorktrees, FlakySync, Path]:
    sync = FlakySync(mode=mode, leave=leave)
    gw = flaky_gw(env, sync)
    expected: type[BaseException] = KilledError if mode == "kill" else WorktreeError
    with pytest.raises(expected):
        gw.start(PROJECT, STORY, TOUCHES)
    return gw, sync, story_path(env)


@pytest.mark.parametrize("flow", ["start", "finish"])
@pytest.mark.parametrize("mode", ["fail", "kill"])
def test_ignored_files_left_by_an_unfinished_sync_are_not_work(
    env: Env, mode: str, flow: str
) -> None:
    seed(env)
    guard = Guard.make(env)
    gw, sync, path = left_by_a_sync(env, mode, IGNORED)
    assert all((path / name).is_file() for name in IGNORED)
    assert status_entries(path) == {}, "git must ignore the files the sync left"
    sync.mode = "ok"

    if flow == "start":
        wt = gw.start(PROJECT, STORY, TOUCHES)
        assert_prepared(env, gw, wt, sync, tip="", syncs=2)
    else:
        gw.finish(story(env, path))
        assert not path.exists()
        assert path.resolve() not in registered(env.repo)
        assert branch_exists(env.repo, BRANCH)
        wt = gw.start(PROJECT, STORY, TOUCHES)
        assert_prepared(env, gw, wt, sync, tip="", syncs=2)
    guard.check(refs=False, removed=path)


@pytest.mark.parametrize("flow", ["start", "finish"])
@pytest.mark.parametrize(
    "kind",
    [
        "an untracked file that is not ignored",
        "a file named like an ignored folder",
        "a tracked edit",
    ],
)
def test_other_files_beside_ignored_ones_are_still_refused_and_kept(
    env: Env, kind: str, flow: str
) -> None:
    seed(env)
    guard = Guard.make(env)
    gw, sync, path = left_by_a_sync(env, "fail", IGNORED)
    sync.mode = "ok"
    if kind == "an untracked file that is not ignored":
        write(path / "src" / "notes.txt", "todo\n")
        listed = {"src/notes.txt": "??"}
    elif kind == "a file named like an ignored folder":
        write(path / "src" / "y.egg-info", "a file, not a folder\n")
        listed = {"src/y.egg-info": "??"}
    else:
        write(path / "README.md", EDIT)
        listed = {"README.md": " M"}
    assert status_entries(path) == listed
    before = snapshot(path)

    with pytest.raises(WorktreeError) as refusal:
        attempt(gw, env, flow)

    assert str(refusal.value).strip()
    assert snapshot(path) == before
    assert status_entries(path) == listed
    assert path.resolve() in registered(env.repo)
    assert sync.count(path) == 1, "nothing may be prepared over a person's file"
    guard.check(refs=False)


# 3. below .tmp anything may lie


def scratch_repo(folder: Path) -> Path:
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "core.longpaths", "true")
    write(folder / "a.txt", "a\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "scratch")
    return folder


def link_of(
    repo: Path, folder: Path, branch: str, *, source: Path | None = None
) -> Path:
    git(source or repo, "worktree", "add", "-q", "-b", branch, folder.as_posix())
    return folder


def point(folder: Path, gitdir: Path, *, relative: bool) -> None:
    text = Path(os.path.relpath(gitdir, folder)).as_posix() if relative else str(gitdir)
    # git hides a `.git` file on Windows and a hidden file cannot be overwritten.
    (folder / ".git").unlink(missing_ok=True)
    write(folder / ".git", f"gitdir: {text}\n")


@pytest.mark.parametrize("pointer", ["absolute", "relative"])
def test_a_scratch_repository_with_its_own_linked_worktree_below_tmp_is_removed(
    env: Env, pointer: str
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    scratch = scratch_repo(wt.path / ".tmp" / "scratch")
    linked = link_of(scratch, wt.path / ".tmp" / "linked", "lk")
    if pointer == "relative":
        point(linked, registration_of(linked), relative=True)
    assert git(linked, "rev-parse", "--is-inside-work-tree") == "true"

    outcome = finish_bounded(env, wt)

    assert outcome is None, str(outcome)
    assert_finished_or_whole(env, wt, outcome)
    guard.check(removed=wt.path)


def test_scratch_worktrees_nested_as_pytest_leaves_them_are_removed(env: Env) -> None:
    wt = env.start()
    guard = Guard.make(env)
    case = wt.path / ".tmp" / "pt" / "o" / "p0" / "c0"
    scratch = scratch_repo(case / "repo")
    linked = link_of(scratch, case / "linked", "lk")
    link_of(scratch, case / "linked-linked", "lk2", source=linked)
    assert (case / "linked-linked" / ".git").is_file()
    assert git(case / "linked-linked", "rev-parse", "--is-inside-work-tree") == "true"

    outcome = finish_bounded(env, wt)

    assert outcome is None, str(outcome)
    assert_finished_or_whole(env, wt, outcome)
    guard.check(removed=wt.path)


CONTROLS = [
    "a worktree of this repository inside the folder",
    "a worktree of this repository below .tmp",
    "a pointer outside .tmp, its repository outside the folder",
    "a pointer outside .tmp, its repository inside the folder",
    "a pointer below .tmp to a registration outside .tmp",
    "a pointer below .tmp, relative with .., to a registration outside .tmp",
    "a pointer below .tmp to this worktree's own registration",
]


@pytest.mark.parametrize("kind", CONTROLS)
def test_a_registration_that_is_not_scratch_is_still_refused_and_kept(
    env: Env, tmp_path: Path, kind: str
) -> None:
    wt = env.start()
    outside = scratch_repo(tmp_path / "outside")
    if kind == CONTROLS[0]:
        offender = link_of(env.repo, wt.path / "inner", "inner")
    elif kind == CONTROLS[1]:
        offender = link_of(env.repo, wt.path / ".tmp" / "inner", "inner")
    elif kind == CONTROLS[2]:
        offender = link_of(outside, wt.path / "linked", "lk")
    elif kind == CONTROLS[3]:
        inside = scratch_repo(wt.path / "other" / "scratch")
        offender = link_of(inside, wt.path / "other" / "linked", "lk")
    elif kind == CONTROLS[4]:
        offender = link_of(outside, wt.path / ".tmp" / "linked", "lk")
    elif kind == CONTROLS[5]:
        offender = link_of(outside, wt.path / ".tmp" / "linked", "lk")
        point(offender, registration_of(offender), relative=True)
        assert ".." in (offender / ".git").read_text(encoding="utf-8")
    else:
        offender = wt.path / ".tmp" / "dup"
        point(offender, registration_of(wt.path), relative=False)
    guard = Guard.make(env, victim=outside)
    before = snapshot(wt.path)
    registrations = registered(env.repo)

    outcome = finish_bounded(env, wt)

    assert outcome is not None, "finish removed a worktree that holds a registration"
    assert offender.exists()
    assert snapshot(wt.path) == before
    assert registered(env.repo) == registrations
    assert_finished_or_whole(env, wt, outcome)
    guard.check()


# 4. guards on an unfinished checkout


def unfinished(env: Env, how: str) -> tuple[GitWorktrees, Path]:
    if how == "failed sync":
        gw, _, path = left_by_a_sync(env, "fail", ())
        return gw, path
    path = story_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    git(env.repo, "worktree", "add", "-q", "-b", BRANCH, path.as_posix(), BASE_REF)
    return flaky_gw(env, FlakySync(mode="ok")), path


@pytest.mark.parametrize("flow", ["start", "finish"])
@pytest.mark.parametrize("how", ["failed sync", "never marked"])
@pytest.mark.parametrize("edit", [EDIT, "something else entirely\n"])
def test_a_tracked_edit_in_an_unfinished_checkout_is_refused_and_kept(
    env: Env, how: str, edit: str, flow: str
) -> None:
    seed(env)
    guard = Guard.make(env)
    gw, path = unfinished(env, how)
    write(path / "README.md", edit)
    before = snapshot(path)

    with pytest.raises(WorktreeError) as refusal:
        attempt(gw, env, flow)

    assert str(refusal.value).strip()
    assert (path / "README.md").read_bytes() == edit.encode()
    assert snapshot(path) == before
    assert status_entries(path) == {"README.md": " M"}
    assert path.resolve() in registered(env.repo)
    assert head_sha(path) == ref_sha(env.repo, BASE_REF)
    guard.check(refs=False)


@pytest.mark.parametrize("flow", ["start", "finish"])
@pytest.mark.parametrize("how", ["failed sync", "never marked"])
def test_a_staged_only_edit_in_an_unfinished_checkout_is_refused_and_kept(
    env: Env, how: str, flow: str
) -> None:
    seed(env)
    guard = Guard.make(env)
    gw, path = unfinished(env, how)
    write(path / "README.md", EDIT)
    git(path, "add", "--", "README.md")
    write(path / "README.md", "base\n")
    registration = registration_of(path)
    index = (registration / "index").read_bytes()
    assert staged_paths(path) == "README.md"
    assert status_entries(path) == {"README.md": "MM"}
    before = snapshot(path)

    with pytest.raises(WorktreeError) as refusal:
        attempt(gw, env, flow)

    assert str(refusal.value).strip()
    assert snapshot(path) == before
    assert staged_paths(path) == "README.md"
    assert git_raw(path, "show", ":README.md") == EDIT
    assert (registration / "index").read_bytes() == index
    assert path.resolve() in registered(env.repo)
    guard.check(refs=False)
