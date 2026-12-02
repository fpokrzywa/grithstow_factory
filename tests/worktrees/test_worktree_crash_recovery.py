"""S0-4 re-review 1: a crash in `git worktree add`, and a checkout without the ready mark.

The crashed states are made by hand from a real `git worktree add` (a real kill at that
step is not reproducible quickly): the lock reason "initializing" after a complete and
a partial checkout, a stale index.lock with no index and half the files, a null id in
HEAD, a folder without .git, a lock left with the folder missing, and a tracked file cut
short. After each, start returns a worktree that is clean, complete, can commit and can
be finished; finish called first removes the remains and start then works. Refused with
nothing removed: a lock with another reason, and a checkout without the mark that holds a
commit, a staged file or an untracked file that is not a dropping.

Everything is under tmp_path (the rmtree below removes a folder of the test's own
worktree inside tmp_path).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from worktree_guard import Guard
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

from grithstow.worktrees import Worktree, WorktreeError

FILES = [f"src/app/f{n}.py" for n in range(6)] + ["docs/notes.md"]
STATES = [
    "lock initializing, complete checkout",
    "lock initializing, partial checkout",
    "stale index.lock, no index, half the files",
    "HEAD null id",
    "folder without .git",
    "lock left, folder missing",
    "tracked file cut short",
]


def seed_base(env: Env) -> None:
    for name in FILES:
        write(env.repo / name, f"# {name}\n" + "x = 1\n" * 20)
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-q", "-m", "files")
    git(env.repo, "branch", "-f", BASE_REF, "HEAD")


def hand_made(env: Env, state: str) -> tuple[Path, Path]:
    """git worktree add by hand (no ready mark), then damaged as a crash would leave it."""
    path = env.work_root / PROJECT / STORY
    path.parent.mkdir(parents=True, exist_ok=True)
    git(
        env.repo,
        "worktree",
        "add",
        "-q",
        "-b",
        f"story/{STORY}",
        path.as_posix(),
        BASE_REF,
    )
    gitdir = Path(git(path, "rev-parse", "--absolute-git-dir"))

    def half() -> None:
        for name in FILES[::2]:
            (path / name).unlink()
        (gitdir / "index").unlink()

    if state == "lock initializing, complete checkout":
        write(gitdir / "locked", "initializing")
    elif state == "lock initializing, partial checkout":
        write(gitdir / "locked", "initializing")
        half()
    elif state == "stale index.lock, no index, half the files":
        write(gitdir / "index.lock", "")
        half()
    elif state == "HEAD null id":
        write(gitdir / "HEAD", "0" * 40 + "\n")
        half()
    elif state == "folder without .git":
        (path / ".git").unlink()
    elif state == "lock left, folder missing":
        write(gitdir / "locked", "initializing")
        shutil.rmtree(path)
    else:
        with (path / FILES[1]).open("r+b") as stream:
            stream.truncate(7)
    return path, gitdir


def story(env: Env, path: Path) -> Worktree:
    return Worktree(
        project=PROJECT,
        story_id=STORY,
        path=path,
        branch=f"story/{STORY}",
        base_ref=BASE_REF,
        base_sha=ref_sha(env.repo, BASE_REF),
        touches=TOUCHES,
    )


def assert_prepared(env: Env, wt: Worktree, *, finish: bool) -> None:
    assert wt.path.is_dir()
    assert wt.path.resolve() in registered(env.repo)
    assert status_entries(wt.path) == {}
    assert git(wt.path, "ls-files", "--deleted") == ""
    for name in FILES:
        assert (wt.path / name).read_text(encoding="utf-8") == git_raw(
            env.repo, "show", f"{BASE_REF}:{name}"
        )
    assert [p.resolve() for p in env.sync.calls].count(wt.path.resolve()) == 1
    if finish:
        write(wt.path / "src" / "app" / "new.py", "n = 1\n")
        sha = env.gw().commit(wt, "S0-4: new", ("src/app/new.py",))
        assert sha == head_sha(wt.path)
        env.gw().finish(wt)
        assert not wt.path.exists()
        assert wt.path.resolve() not in registered(env.repo)
        assert branch_exists(env.repo, wt.branch)


@pytest.mark.parametrize("state", STATES)
def test_start_repairs_a_crashed_worktree_add(env: Env, state: str) -> None:
    seed_base(env)
    guard = Guard.make(env)
    path, _ = hand_made(env, state)

    wt = env.start()

    assert wt.path.resolve() == path.resolve()
    assert_prepared(env, wt, finish=True)
    guard.check(refs=False)


@pytest.mark.parametrize("state", STATES)
def test_finish_first_removes_the_remains_and_start_works_after_it(
    env: Env, state: str
) -> None:
    seed_base(env)
    guard = Guard.make(env)
    path, gitdir = hand_made(env, state)

    env.gw().finish(story(env, path))

    assert not path.exists()
    assert path.resolve() not in registered(env.repo)
    assert not gitdir.exists()
    assert branch_exists(env.repo, f"story/{STORY}")
    wt = env.start()
    assert_prepared(env, wt, finish=False)
    guard.check(refs=False)


def work_in(path: Path, gitdir: Path, kind: str) -> None:
    if kind == "another lock reason":
        write(gitdir / "locked", "held by a person")
    elif kind == "a commit":
        commit_file(path, "src/app/work.py", "w = 1\n", "work")
    elif kind == "a staged file":
        write(path / "src" / "app" / "staged.py", "s = 1\n")
        git(path, "add", "--", "src/app/staged.py")
    else:
        write(path / "notes.txt", "todo\n")


@pytest.mark.parametrize("flow", ["start", "finish"])
@pytest.mark.parametrize(
    "kind", ["another lock reason", "a commit", "a staged file", "an untracked file"]
)
def test_a_checkout_without_the_mark_that_holds_work_is_refused_and_kept(
    env: Env, kind: str, flow: str
) -> None:
    seed_base(env)
    guard = Guard.make(env)
    path, gitdir = hand_made(env, "lock initializing, complete checkout")
    (gitdir / "locked").unlink()
    work_in(path, gitdir, kind)
    head = head_sha(path)
    staged = staged_paths(path)
    before = {p.name for p in path.rglob("*") if p.is_file()}

    def attempt() -> None:
        if flow == "start":
            env.start()
        else:
            env.gw().finish(story(env, path))

    with pytest.raises(WorktreeError) as refusal:
        attempt()

    assert str(refusal.value).strip()
    assert path.is_dir()
    assert path.resolve() in registered(env.repo)
    assert {p.name for p in path.rglob("*") if p.is_file()} == before
    assert head_sha(path) == head
    assert staged_paths(path) == staged
    assert (gitdir / "locked").exists() == (kind == "another lock reason")
    guard.check(refs=False)
