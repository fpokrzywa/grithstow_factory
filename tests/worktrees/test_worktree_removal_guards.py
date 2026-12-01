"""S0-4 re-review 2 and 3: kept files are told, and the removal guards are each tested.

Hooks: the removal steps are replaced in `grithstow.worktrees.manager` (names used:
probe_files, remove_tree, restore_tree) by wrappers that add a file, or that raise Crash
(a BaseException standing for a killed process) at the step. The cleanup functions
`check_tree` and `remove_tree` are also called directly on folders in tmp_path.
If a step is renamed, these tests fail loudly with an AttributeError.

Folder names the tests rely on: `.checking-<story>`, `.removing-<story>-<32 hex>` (with
the inventory record of the same name in the registration folder) and
`.preserved-<story>-<random>` beside the worktrees.

Everything lives in tmp_path; victim folders hold only files made here.
"""

from __future__ import annotations

import importlib
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from test_worktree_in_use import occupy
from worktree_guard import (
    DEADLINE,
    FinishRun,
    Guard,
    assert_finished_or_whole,
    is_windows,
    make_victim,
    snapshot,
    stop_process,
)
from worktree_support import (
    PROJECT,
    STORY,
    TOUCHES,
    Env,
    git,
    link_out,
    registered,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError
from grithstow.worktrees import manager as manager_module
from grithstow.worktrees.cleanup import EntryChangedError, check_tree, remove_tree

cleanup_module: ModuleType = importlib.import_module("grithstow.worktrees.cleanup")


class Crash(BaseException):
    """Stands for a process killed at this step."""


def raise_crash(*_args: object) -> None:
    raise Crash


def git_dir(wt: Worktree) -> Path:
    return Path(git(wt.path, "rev-parse", "--absolute-git-dir"))


def interrupted(
    env: Env, monkeypatch: pytest.MonkeyPatch, step: str, wt: Worktree
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(manager_module, step, raise_crash)
        with pytest.raises(Crash):
            env.gw().finish(wt)


def asides(wt: Worktree) -> list[Path]:
    return sorted(wt.path.parent.glob(f".removing-{wt.story_id}-*"))


def kept(wt: Worktree) -> list[Path]:
    return sorted(wt.path.parent.glob(".preserved-*"))


def assert_kept_once(
    wt: Worktree, refusal: pytest.ExceptionInfo[WorktreeError], name: str
) -> Path:
    folders = kept(wt)
    assert len(folders) == 1, f"expected one .preserved- folder, found {folders}"
    folder = folders[0]
    assert re.fullmatch(rf"\.preserved-{wt.story_id}-[0-9A-Za-z]+", folder.name)
    assert str(refusal.value).count(str(folder)) == 1, str(refusal.value)
    assert [p for p in folder.rglob(name) if p.is_file()], "the kept file is not in it"
    return folder


# ---- 2. kept files are told -------------------------------------------------------


def test_a_file_landing_during_the_deletion_is_kept_and_named_once(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    real = manager_module.remove_tree
    state = {"hooked": False}

    def hook(path: Path, inventory: dict[str, int] | None = None) -> None:
        if not state["hooked"] and path.name.startswith(".removing-"):
            state["hooked"] = True
            write(path / "late.txt", "late\n")
        real(path, inventory)

    with monkeypatch.context() as patch:
        patch.setattr(manager_module, "remove_tree", hook)
        with pytest.raises(WorktreeError) as refusal:
            env.gw().finish(wt)

    assert state["hooked"]
    assert_kept_once(wt, refusal, "late.txt")
    assert env.start().path == wt.path
    guard.check(refs=False)


@pytest.mark.parametrize("by", ["finish", "start"])
def test_a_file_landing_after_an_interrupted_removal_is_kept_and_named_once(
    env: Env, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    interrupted(env, monkeypatch, "remove_tree", wt)
    (aside,) = asides(wt)
    write(aside / "late.txt", "late\n")

    def attempt() -> None:
        if by == "finish":
            env.gw().finish(wt)
        else:
            env.start()

    with pytest.raises(WorktreeError) as refusal:
        attempt()

    assert_kept_once(wt, refusal, "late.txt")
    assert env.start().path == wt.path
    guard.check(refs=False)


def test_the_old_path_written_again_during_the_removal_is_named(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    real = manager_module.remove_tree

    def hook(path: Path, inventory: dict[str, int] | None = None) -> None:
        if path.name.startswith(".removing-") and not wt.path.exists():
            write(wt.path / "again.txt", "again\n")
        real(path, inventory)

    with monkeypatch.context() as patch:
        patch.setattr(manager_module, "remove_tree", hook)
        with pytest.raises(WorktreeError) as refusal:
            env.gw().finish(wt)

    assert str(wt.path) in str(refusal.value)
    assert (wt.path / "again.txt").read_text(encoding="utf-8") == "again\n"
    guard.check(removed=wt.path, refs=False)  # its registration is gone (contract)


@pytest.mark.parametrize("by", ["finish", "start"])
def test_a_resumed_removal_with_the_old_path_occupied_names_both(
    env: Env, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    interrupted(env, monkeypatch, "remove_tree", wt)
    (aside,) = asides(wt)
    write(wt.path / "occupant.txt", "occupied\n")

    def attempt() -> None:
        if by == "finish":
            env.gw().finish(wt)
        else:
            env.start()

    with pytest.raises(WorktreeError) as refusal:
        attempt()

    message = str(refusal.value)
    assert str(wt.path) in message
    assert str(aside) in message
    assert (wt.path / "occupant.txt").read_text(encoding="utf-8") == "occupied\n"
    assert aside.is_dir()
    guard.check(refs=False)


# ---- 3. guards: a change during the check, after the move --------------------------


@pytest.mark.parametrize(
    "change", ["new untracked file", "tracked edit", "replaced file"]
)
def test_a_change_made_during_the_probe_is_refused_and_kept(
    env: Env, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    wt = env.start()
    write(wt.path / ".tmp" / "x.txt", "old\n")
    guard = Guard.make(env)
    real: Callable[..., None] = manager_module.probe_files

    def hook(checking: Path, *rest: Any) -> None:
        real(checking, *rest)
        if change == "new untracked file":
            write(checking / "late.txt", "late\n")
        elif change == "tracked edit":
            write(checking / ".gitignore", ".venv/\n.tmp/\n# edited\n")
        else:
            spare = write(checking / ".tmp" / "spare.txt", "spare\n")
            os.replace(spare, checking / ".tmp" / "x.txt")

    with monkeypatch.context() as patch:
        patch.setattr(manager_module, "probe_files", hook)
        outcome = FinishRun(env, wt).start().result(DEADLINE)

    assert isinstance(outcome, WorktreeError), "finish accepted a late change"
    assert_finished_or_whole(env, wt, outcome)
    expected = {
        "new untracked file": (wt.path / "late.txt", "late\n"),
        "tracked edit": (wt.path / ".gitignore", ".venv/\n.tmp/\n# edited\n"),
        "replaced file": (wt.path / ".tmp" / "x.txt", "spare\n"),
    }[change]
    assert expected[0].read_text(encoding="utf-8") == expected[1]
    guard.check()


# ---- 3. guards: the deletion step itself ------------------------------------------


def test_remove_tree_removes_a_junction_without_entering_it(tmp_path: Path) -> None:
    victim = make_victim(tmp_path)
    doomed = tmp_path / "doomed"
    write(doomed / "a.txt", "a\n")
    write(doomed / "sub" / "b.txt", "b\n")
    link_out(doomed / "sub" / "link", victim)
    before = snapshot(victim)

    remove_tree(doomed)

    assert not doomed.exists()
    assert snapshot(victim) == before


def inventoried(tmp_path: Path) -> tuple[Path, dict[str, int]]:
    folder = tmp_path / "folder"
    write(folder / "a.txt", "a\n")
    write(folder / "sub" / "b.txt", "b\n")
    (folder / "sub" / "d").mkdir()
    inventory: dict[str, int] = {}
    check_tree(folder, inventory)
    return folder, inventory


def test_remove_tree_refuses_an_entry_that_appears_after_the_inventory(
    tmp_path: Path,
) -> None:
    folder, inventory = inventoried(tmp_path)
    late = write(folder / "sub" / "late.txt", "late\n")

    with pytest.raises(EntryChangedError):
        remove_tree(folder, inventory)

    assert late.read_text(encoding="utf-8") == "late\n"


def test_remove_tree_refuses_an_entry_replaced_after_the_inventory(
    tmp_path: Path,
) -> None:
    folder, inventory = inventoried(tmp_path)
    spare = write(tmp_path / "spare.txt", "replacement\n")
    os.replace(spare, folder / "a.txt")

    with pytest.raises(EntryChangedError):
        remove_tree(folder, inventory)

    assert (folder / "a.txt").read_text(encoding="utf-8") == "replacement\n"


def test_remove_tree_refuses_a_folder_swapped_for_a_junction_after_the_inventory(
    tmp_path: Path,
) -> None:
    victim = make_victim(tmp_path)
    folder, inventory = inventoried(tmp_path)
    os.replace(folder / "sub" / "d", tmp_path / "moved-d")
    link_out(folder / "sub" / "d", victim)
    before = snapshot(victim)

    with pytest.raises(EntryChangedError):
        remove_tree(folder, inventory)

    assert snapshot(victim) == before


# ---- 3. guards: a crash at .checking- or .removing- --------------------------------


@pytest.mark.parametrize("by", ["start", "finish"])
def test_a_crash_at_checking_is_restored_by_the_next_call(
    env: Env, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    wt = env.start()
    marker = write(wt.path / ".tmp" / "marker.txt", "mine\n")
    guard = Guard.make(env)
    with monkeypatch.context() as patch:
        patch.setattr(manager_module, "probe_files", raise_crash)
        patch.setattr(manager_module, "restore_tree", raise_crash)
        with pytest.raises(Crash):
            env.gw().finish(wt)
    checking = wt.path.with_name(f".checking-{STORY}")
    assert checking.is_dir()
    assert not wt.path.exists()

    if by == "start":
        assert env.start() == wt
        assert marker.read_text(encoding="utf-8") == "mine\n"
        assert wt.path.resolve() in registered(env.repo)
        assert not checking.exists()
    else:
        env.gw().finish(wt)
        assert not wt.path.exists()
        assert not checking.exists()
        assert wt.path.resolve() not in registered(env.repo)
    guard.check(removed=wt.path if by == "finish" else None, refs=False)


@pytest.mark.parametrize("by", ["start", "finish"])
def test_a_crash_in_the_deletion_is_completed_by_the_next_call(
    env: Env, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    wt = env.start()
    write(wt.path / ".tmp" / "marker.txt", "mine\n")
    guard = Guard.make(env)
    registration = git_dir(wt)
    interrupted(env, monkeypatch, "remove_tree", wt)
    (aside,) = asides(wt)
    assert re.fullmatch(rf"\.removing-{STORY}-[0-9a-f]{{32}}", aside.name)
    assert (registration / aside.name).is_file(), "no inventory record"
    assert not wt.path.exists()

    if by == "finish":
        env.gw().finish(wt)
        assert not wt.path.exists()
    else:
        fresh = env.gw().start(PROJECT, STORY, TOUCHES)
        assert fresh.path.is_dir()
        assert not (fresh.path / ".tmp" / "marker.txt").exists()
        assert fresh.path.resolve() in registered(env.repo)
    assert not aside.exists(), "the moved folder was never removed"
    assert not (registration / aside.name).exists()
    guard.check(removed=wt.path if by == "finish" else None, refs=False)


# ---- 3. guards: read-only files in the probe --------------------------------------


def make_read_only(path: Path) -> Path:
    write(path, "read only\n")
    os.chmod(path, stat.S_IREAD)
    return path


def is_read_only(path: Path) -> bool:
    return not os.access(path, os.W_OK)


def test_a_read_only_file_does_not_block_finish(env: Env) -> None:
    wt = env.start()
    guard = Guard.make(env)
    make_read_only(wt.path / ".tmp" / "ro.txt")

    outcome = FinishRun(env, wt).start().result(DEADLINE)

    assert outcome is None, f"a read-only file blocked finish: {outcome}"
    assert_finished_or_whole(env, wt, None)
    guard.check(removed=wt.path)


def test_a_read_only_file_is_read_only_again_after_a_refusal(
    env: Env, tmp_path: Path
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    ro = make_read_only(wt.path / ".tmp" / "a-ro.txt")
    proc = occupy("running program", wt, tmp_path)
    try:
        outcome = FinishRun(env, wt).start().result(DEADLINE - 1)
        if is_windows():
            assert outcome is not None
        assert_finished_or_whole(env, wt, outcome)
        if outcome is not None:
            assert is_read_only(ro), "the read-only bit was not restored"
            assert not (git_dir(wt) / "grithstow-probe-readonly").exists()
        guard.check(removed=wt.path if outcome is None else None)
    finally:
        stop_process(proc)


def test_the_read_only_bit_is_restored_after_a_crash_in_the_probe(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    ro = make_read_only(wt.path / ".tmp" / "ro.txt")
    if os.name != "nt":
        assert FinishRun(env, wt).start().result(DEADLINE) is None
        return
    real_handle = cleanup_module._windows_handle
    real_chmod = os.chmod

    def handle(path: Path, kernel: Any, access: int, sharing: int) -> Any:
        if access == 2 and Path(path).name == "ro.txt":  # its write probe
            raise Crash
        return real_handle(path, kernel, access, sharing)

    def chmod(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        if mode == stat.S_IREAD:  # the restoration of the read-only bit
            raise Crash
        real_chmod(path, mode, *args, **kwargs)

    journal = git_dir(wt) / "grithstow-probe-readonly"
    with monkeypatch.context() as patch:
        patch.setattr(cleanup_module, "_windows_handle", handle)
        patch.setattr(os, "chmod", chmod)
        with pytest.raises(Crash):
            env.gw().finish(wt)
    assert journal.exists(), "no restoration record after the crash"
    assert not is_read_only(wt.path.with_name(f".checking-{STORY}") / ".tmp" / "ro.txt")

    assert env.start() == wt

    assert is_read_only(ro), "the read-only bit was not restored"
    assert not journal.exists()
    assert wt.path.resolve() in registered(env.repo)
    guard.check(refs=False)
