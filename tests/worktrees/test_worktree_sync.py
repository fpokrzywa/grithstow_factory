"""S0-4 review finding 4a: the real `uv sync` path, and a start that did not finish.

A scratch project with no dependencies (so nothing is downloaded) gets a .venv per
worktree through the real uv, offline. uv missing from PATH, and a sync that fails, are
WorktreeError; the next start prepares the worktree again and calls sync again, with the
spy and, quickly, for real. A registered worktree without the ready mark (a killed start)
is prepared by the next start.

Everything is under tmp_path; uv's cache is a folder there. No network is used:
UV_OFFLINE and UV_NO_NETWORK are set and the command itself says --offline.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from worktree_guard import Guard, base_python
from worktree_support import (
    BASE_REF,
    PROJECT,
    STORY,
    TOUCHES,
    Checkout,
    Env,
    branch_exists,
    git,
    registered,
    write,
)

from grithstow.worktrees import GitWorktrees, WorktreeError

PYPROJECT = (
    '[project]\nname = "scratch"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
    "dependencies = []\n\n[tool.uv]\npackage = false\n"
)


@pytest.fixture(autouse=True)
def offline_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_NO_NETWORK", "1")
    monkeypatch.setenv("UV_CACHE_DIR", (tmp_path / "uv-cache").as_posix())
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")


def lock_file(tmp_path: Path) -> str:
    """uv.lock text for the no-dependency project, made by uv offline in a scratch folder."""
    folder = tmp_path / "lockgen"
    write(folder / "pyproject.toml", PYPROJECT)
    subprocess.run(
        ["uv", "lock", "--offline", "--python", str(base_python())],
        cwd=folder,
        check=True,
        capture_output=True,
        timeout=120,
    )
    return (folder / "uv.lock").read_text(encoding="utf-8")


def commit_project(env: Env, *, lock: str | None) -> Checkout:
    write(env.repo / "pyproject.toml", PYPROJECT)
    if lock is not None:
        write(env.repo / "uv.lock", lock)
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-q", "-m", "scratch project")
    git(env.repo, "branch", "-f", BASE_REF, "HEAD")
    return Checkout(
        repo=env.repo,
        remote=env.remote,
        base_sha=git(env.repo, "rev-parse", BASE_REF),
    )


def real_gw(env: Env) -> GitWorktrees:
    return GitWorktrees(
        env.repo,
        project=PROJECT,
        work_root=env.work_root,
        base_ref=BASE_REF,
        python=Path(sys.executable),
        temp_roots=(),
    )


def test_two_worktrees_each_get_their_own_venv_from_the_real_uv_offline(
    env: Env, tmp_path: Path
) -> None:
    commit_project(env, lock=lock_file(tmp_path))
    gw = real_gw(env)

    first = gw.start(PROJECT, "S0-4", TOUCHES)
    second = gw.start(PROJECT, "S0-5", TOUCHES)

    venvs = [first.path / ".venv", second.path / ".venv"]
    for venv in venvs:
        assert (venv / "pyvenv.cfg").is_file()
        assert venv.resolve().is_relative_to(venv.parent.resolve()), "a shared .venv"
    assert venvs[0].resolve() != venvs[1].resolve()
    assert not (env.repo / ".venv").exists()
    assert gw.start(PROJECT, "S0-4", TOUCHES) == first


def test_uv_missing_from_path_is_a_worktree_error_and_creates_nothing(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit_project(env, lock=lock_file(tmp_path))
    git_found = shutil.which("git")
    assert git_found
    git_dir = Path(git_found).parent
    assert not (git_dir / "uv").exists()
    assert not (git_dir / "uv.exe").exists()
    guard = Guard.make(env)
    before = registered(env.repo)
    monkeypatch.setenv("PATH", str(git_dir))
    gw = real_gw(env)

    with pytest.raises(WorktreeError) as refusal:
        gw.start(PROJECT, STORY, TOUCHES)

    assert str(refusal.value).strip()
    assert registered(env.repo) == before
    assert not branch_exists(env.repo, f"story/{STORY}")
    assert not (env.work_root / PROJECT / STORY).exists()
    guard.check()


def test_a_failing_sync_is_an_error_and_the_next_start_prepares_it_again(
    env: Env,
) -> None:
    calls: list[Path] = []
    broken = [True]

    def sync(path: Path) -> None:
        calls.append(path)
        if broken[0]:
            raise RuntimeError("the sync failed")

    gw = GitWorktrees(
        env.repo,
        project=PROJECT,
        work_root=env.work_root,
        base_ref=BASE_REF,
        sync=sync,
        temp_roots=(),
    )
    guard = Guard.make(env)

    with pytest.raises(WorktreeError):
        gw.start(PROJECT, STORY, TOUCHES)
    broken[0] = False
    wt = gw.start(PROJECT, STORY, TOUCHES)

    assert len(calls) == 2
    assert calls[0] == calls[1] == wt.path
    assert wt.path.is_dir()
    assert wt.path.resolve() in registered(env.repo)
    assert gw.start(PROJECT, STORY, TOUCHES) == wt
    assert len(calls) == 2, "a prepared worktree must not be synced again"
    guard.check(refs=False)


def test_a_failing_real_sync_is_an_error_and_the_next_start_syncs_again_for_real(
    env: Env, tmp_path: Path
) -> None:
    lock = lock_file(tmp_path)
    commit_project(env, lock=None)  # --frozen cannot work without a lock file
    guard = Guard.make(env)
    gw = real_gw(env)
    before = registered(env.repo)

    with pytest.raises(WorktreeError):
        gw.start(PROJECT, STORY, TOUCHES)

    (created,) = registered(env.repo) - before
    assert created.is_dir()
    write(created / "uv.lock", lock)  # the cause is fixed in the folder that was left
    wt = gw.start(PROJECT, STORY, TOUCHES)

    assert wt.path.resolve() == created
    assert (wt.path / ".venv" / "pyvenv.cfg").is_file()
    assert gw.start(PROJECT, STORY, TOUCHES) == wt
    guard.check(refs=False)


def test_a_killed_start_a_registered_worktree_without_the_ready_mark_is_prepared(
    env: Env,
) -> None:
    path = env.work_root / PROJECT / STORY
    path.parent.mkdir(parents=True)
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
    guard = Guard.make(env)
    synced = len(env.sync.calls)

    wt = env.start()

    assert wt.path.resolve() == path.resolve()
    assert env.sync.calls[synced:] == [wt.path]
    assert wt.path.resolve() in registered(env.repo)
    assert env.start() == wt
    assert len(env.sync.calls) == synced + 1, "prepared once, not on every start"
    guard.check(refs=False)
