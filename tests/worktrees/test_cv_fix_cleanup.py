"""CV-fix C: behaviour of `grithstow.worktrees.cleanup` that a Linux run must still see.

The Windows half of the cleanup module (long-path prefixes, the kernel32 handles that pin
an entry, the read-only restoration after a crash, the removal walk) only runs on Windows
for real. These tests drive that code on any platform by standing in for the operating
system at the module's own seams: the `sys` name the module reads, `_windows_kernel`
(the two kernel32 calls), `_long_path`, `time`, and the file attributes `Path.lstat`
reports. Everything else is real: the files, folders, links and permissions all live in
pytest's tmp_path, and the checks are on what is removed, what is kept and what is raised.

Seams used: names in `grithstow.worktrees.cleanup` (sys, time, _long_path,
_windows_kernel) and `ctypes.WinDLL`, `ctypes.WinError`, `ctypes.get_last_error`. If one
is renamed these tests fail loudly with an AttributeError or a changed result.
"""

from __future__ import annotations

import ctypes
import importlib
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast

import pytest
from worktree_support import link_out

from grithstow.worktrees import WorktreeError
from grithstow.worktrees.cleanup import (
    EntryChangedError,
    check_tree,
    gitdir_pointer,
    move_aside,
    probe_files,
    remove_tree,
    restore_tree,
)

cleanup_module: ModuleType = importlib.import_module("grithstow.worktrees.cleanup")

ARCHIVE = stat.FILE_ATTRIBUTE_ARCHIVE
DIRECTORY = stat.FILE_ATTRIBUTE_DIRECTORY
READONLY = stat.FILE_ATTRIBUTE_READONLY
REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT
PIN = 0x80000000  # the read access every pinned entry is opened with
WRITE_PROBE = 2  # FILE_WRITE_DATA, the mapped-image probe


def plain(path: Path | str) -> Path:
    """The path without a Windows long-path prefix."""
    name = str(path)
    if name.startswith("\\\\?\\"):
        tail = name[4:]
        return Path("\\\\" + tail[4:] if tail.startswith("UNC\\") else tail)
    return Path(name)


class Attributed:
    """A stat result that also reports Windows file attributes."""

    def __init__(self, real: os.stat_result, attributes: int) -> None:
        self._real = real
        self.st_file_attributes = attributes

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def report_attributes(
    monkeypatch: pytest.MonkeyPatch, root: Path, extra: dict[Path, int] | None = None
) -> None:
    """Entries under `root` report file attributes; `extra` adds flags to named entries."""
    real_lstat = Path.lstat
    added = {plain(path): flags for path, flags in (extra or {}).items()}
    base = plain(root)

    def lstat(self: Path) -> os.stat_result:
        info = real_lstat(self)
        entry = plain(self)
        if not entry.is_relative_to(base):
            return info
        attributes = cast("int | None", getattr(info, "st_file_attributes", None))
        if attributes is None:
            if stat.S_ISDIR(info.st_mode):
                attributes = DIRECTORY
            elif stat.S_ISLNK(info.st_mode):
                attributes = REPARSE
            else:
                attributes = ARCHIVE
        attributes |= added.get(entry, 0)
        return cast("os.stat_result", Attributed(info, attributes))

    monkeypatch.setattr(Path, "lstat", lstat)


class Kernel:
    """Stands for kernel32: records every open and close, can watch or refuse an open."""

    def __init__(
        self,
        on_open: Callable[[Path, int, int], None] | None = None,
        *,
        invalid: bool = False,
    ) -> None:
        self.opened: list[tuple[Path, int, int]] = []
        self.closed: list[int] = []
        self.on_open = on_open
        self.invalid = invalid
        self.dll = SimpleNamespace(CreateFileW=self._create, CloseHandle=self._close)

    def _create(
        self,
        name: str,
        access: int,
        sharing: int,
        security: object,
        disposition: int,
        flags: int,
        template: object,
    ) -> int:
        assert security is None
        assert template is None
        assert disposition == 3  # OPEN_EXISTING
        assert flags == 0x02200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        entry = plain(name)
        self.opened.append((entry, access, sharing))
        if self.on_open is not None:
            self.on_open(entry, access, sharing)
        if self.invalid:
            return cast("int", ctypes.c_void_p(-1).value)
        return 100 + len(self.opened)

    def _close(self, handle: int) -> int:
        self.closed.append(handle)
        return 1

    def pinned(self) -> list[Path]:
        return [entry for entry, access, _ in self.opened if access == PIN]


def windows_stand_in(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    kernel: Kernel,
    extra: dict[Path, int] | None = None,
) -> None:
    """The module sees Windows: kernel32 is `kernel`, paths are not long-prefixed."""

    def keep(path: Path) -> Path:
        return path

    def fake_kernel() -> SimpleNamespace:
        return kernel.dll

    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cleanup_module, "_long_path", keep)
    monkeypatch.setattr(cleanup_module, "_windows_kernel", fake_kernel)
    report_attributes(monkeypatch, root, extra)


class Clock:
    """A clock that only moves when the code sleeps."""

    def __init__(self, on_sleep: Callable[[], None] | None = None) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep is not None:
            self.on_sleep()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            cleanup_module,
            "time",
            SimpleNamespace(monotonic=self.monotonic, sleep=self.sleep),
        )


def make_file(path: Path, text: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "ascii")
    return path


def make_tree(root: Path) -> None:
    make_file(root / "a.txt")
    make_file(root / "sub" / "b.txt")
    make_file(root / "sub" / "deeper" / "c.txt")


def inventory_of(root: Path) -> dict[str, int]:
    inventory: dict[str, int] = {}
    check_tree(root, inventory)
    return inventory


def is_read_only(path: Path) -> bool:
    return not path.stat().st_mode & stat.S_IWRITE


def make_writable(path: Path) -> None:
    if path.exists():
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


# --- long-path helpers --------------------------------------------------------------


def test_long_path_prefixes_a_local_path_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))

    result = cleanup_module._long_path(Path("C:\\work\\tree"))

    assert str(result) == "\\\\?\\C:\\work\\tree"


def test_long_path_prefixes_a_network_path_as_unc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))

    result = cleanup_module._long_path(Path("\\\\srv\\share\\tree"))

    assert str(result) == "\\\\?\\UNC\\srv\\share\\tree"


def test_long_path_leaves_a_prefixed_path_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))
    prefixed = Path("\\\\?\\C:\\work\\tree")

    assert str(cleanup_module._long_path(prefixed)) == "\\\\?\\C:\\work\\tree"


def test_long_path_leaves_paths_alone_off_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="linux"))

    assert cleanup_module._long_path(tmp_path) == tmp_path


def test_unprefixed_strips_the_local_prefix_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))

    result = cleanup_module._unprefixed(Path("\\\\?\\C:\\work\\tree"))

    assert str(result) == "C:\\work\\tree"


def test_unprefixed_turns_a_unc_prefix_back_into_a_network_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))

    result = cleanup_module._unprefixed(Path("\\\\?\\UNC\\srv\\share\\tree"))

    assert str(result) == "\\\\srv\\share\\tree"


def test_unprefixed_leaves_an_unprefixed_path_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))

    assert str(cleanup_module._unprefixed(Path("C:\\work\\tree"))) == "C:\\work\\tree"


# --- gitdir_pointer -----------------------------------------------------------------


def test_gitdir_pointer_is_none_for_a_file_that_is_not_a_pointer(
    tmp_path: Path,
) -> None:
    pointer = tmp_path / "pointer"
    pointer.write_bytes(b"ref: refs/heads/main\n")

    assert gitdir_pointer(pointer, tmp_path) is None


def test_gitdir_pointer_resolves_a_relative_target_against_the_folder(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "sub"
    folder.mkdir()
    pointer = folder / ".git"
    pointer.write_bytes(b"gitdir: ../real/.git\r\n")

    assert gitdir_pointer(pointer, folder) == tmp_path / "real" / ".git"


# --- check_tree ---------------------------------------------------------------------


def test_check_tree_refuses_a_folder_that_looks_like_a_repository(
    tmp_path: Path,
) -> None:
    root = tmp_path / "tree"
    inner = root / "inner"
    make_file(inner / "HEAD")
    (inner / "objects").mkdir()
    (inner / "refs").mkdir()

    with pytest.raises(WorktreeError, match="contains a nested repository"):
        check_tree(root)


def test_check_tree_accepts_a_folder_missing_part_of_the_repository_layout(
    tmp_path: Path,
) -> None:
    root = tmp_path / "tree"
    inner = root / "inner"
    make_file(inner / "HEAD")
    (inner / "objects").mkdir()

    folders = check_tree(root)

    assert {plain(folder).relative_to(root).as_posix() for folder in folders} == {
        ".",
        "inner",
        "inner/objects",
    }


def test_check_tree_refuses_a_reparse_point_that_is_not_a_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    odd = make_file(root / "odd")
    report_attributes(monkeypatch, root, {odd: REPARSE})

    with pytest.raises(WorktreeError, match="unsupported reparse point"):
        check_tree(root)


# --- move_aside ---------------------------------------------------------------------


def test_move_aside_on_windows_does_not_check_folder_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tree = tmp_path / "tree"
    make_file(tree / "keep.txt")
    aside = tmp_path / "aside"
    tree.chmod(0o500)
    deadline = 1e12
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "name", "nt")
            move_aside(tree, aside, [tree], deadline)
    finally:
        make_writable(aside)
        aside.chmod(0o700)

    assert not tree.exists()
    assert (aside / "keep.txt").read_text("ascii") == "data"


# --- restore_tree -------------------------------------------------------------------


def test_restore_tree_retries_until_the_place_is_free(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aside = tmp_path / "aside"
    make_file(aside / "keep.txt", "whole")
    path = make_file(tmp_path / "wt", "occupant")
    clock = Clock(on_sleep=path.unlink)
    clock.install(monkeypatch)

    restore_tree(aside, path, tmp_path / "no-journal")

    assert (path / "keep.txt").read_text("ascii") == "whole"
    assert not aside.exists()
    assert clock.sleeps == 1


def test_restore_tree_gives_up_and_says_where_the_whole_worktree_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aside = tmp_path / "aside"
    make_file(aside / "keep.txt", "whole")
    path = tmp_path / "wt"
    make_file(path / "mine.txt", "squatter")
    clock = Clock()
    clock.install(monkeypatch)

    with pytest.raises(WorktreeError) as raised:
        restore_tree(aside, path, tmp_path / "no-journal")

    assert str(raised.value) == (
        f"The whole worktree is at {aside}. "
        f"Start or finish will retry restoration to {path}."
    )
    assert isinstance(raised.value.__cause__, FileExistsError)
    assert clock.sleeps >= 1
    assert (aside / "keep.txt").read_text("ascii") == "whole"
    assert (path / "mine.txt").read_text("ascii") == "squatter"


def test_restore_tree_puts_the_read_only_bit_back_before_moving_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aside = tmp_path / "aside"
    ro = make_file(aside / "ro.txt")
    journal = tmp_path / "journal"
    journal.write_text(json.dumps(["ro.txt", os.lstat(ro).st_ino]), "ascii")
    path = tmp_path / "wt"
    kernel = Kernel()
    monkeypatch.setattr(cleanup_module, "_windows_kernel", lambda: kernel.dll)
    try:
        restore_tree(aside, path, journal)

        assert not aside.exists()
        assert is_read_only(path / "ro.txt")
        assert not journal.exists()
        assert kernel.opened == [
            (aside, PIN, 3),
            (aside / "ro.txt", PIN, 3),
        ]
    finally:
        make_writable(path / "ro.txt")


# --- _restore_readonly --------------------------------------------------------------


@pytest.mark.parametrize("name", ["..", "."])
def test_restore_readonly_refuses_a_record_that_leaves_the_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    journal = tmp_path / "journal"
    journal.write_text(json.dumps([name, 1]), "ascii")
    kernel = Kernel()
    monkeypatch.setattr(cleanup_module, "_windows_kernel", lambda: kernel.dll)

    with pytest.raises(WorktreeError, match="Invalid read-only restoration record"):
        cleanup_module._restore_readonly(root, journal)

    assert kernel.opened == []
    assert journal.exists()


def test_restore_readonly_pins_every_folder_on_the_way_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    ro = make_file(root / "sub" / "ro.txt")
    journal = tmp_path / "journal"
    journal.write_text(json.dumps(["sub/ro.txt", os.lstat(ro).st_ino]), "ascii")
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel)
    try:
        cleanup_module._restore_readonly(root, journal)

        assert [entry for entry, _, _ in kernel.opened] == [root, root / "sub", ro]
        assert {(access, sharing) for _, access, sharing in kernel.opened} == {(PIN, 3)}
        assert len(kernel.closed) == 3
        assert is_read_only(ro)
        assert not journal.exists()
    finally:
        make_writable(ro)


def test_restore_readonly_refuses_a_path_that_was_redirected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    ro = make_file(root / "ro.txt")
    journal = tmp_path / "journal"
    journal.write_text(json.dumps(["ro.txt", os.lstat(ro).st_ino]), "ascii")
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel, {ro: REPARSE})

    with pytest.raises(WorktreeError, match="has been redirected"):
        cleanup_module._restore_readonly(root, journal)

    assert len(kernel.closed) == len(kernel.opened) == 2
    assert not is_read_only(ro)
    assert journal.exists()


def test_restore_readonly_refuses_a_file_that_was_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    ro = make_file(root / "ro.txt")
    journal = tmp_path / "journal"
    journal.write_text(json.dumps(["ro.txt", os.lstat(ro).st_ino + 1]), "ascii")
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel)

    with pytest.raises(WorktreeError, match="was replaced"):
        cleanup_module._restore_readonly(root, journal)

    assert not is_read_only(ro)
    assert journal.exists()
    assert len(kernel.closed) == len(kernel.opened)


def test_restore_readonly_refuses_a_record_that_now_names_a_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    folder = root / "sub"
    folder.mkdir(parents=True)
    journal = tmp_path / "journal"
    journal.write_text(json.dumps(["sub", os.lstat(folder).st_ino]), "ascii")
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel)

    with pytest.raises(WorktreeError, match="was replaced"):
        cleanup_module._restore_readonly(root, journal)

    assert journal.exists()


# --- kernel32 wrappers --------------------------------------------------------------


def test_windows_kernel_declares_the_two_kernel32_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: list[FakeWinDLL] = []

    class FakeWinDLL:
        def __init__(self, name: str, use_last_error: bool = False) -> None:
            self.name = name
            self.use_last_error = use_last_error
            self.CreateFileW = SimpleNamespace(argtypes=None, restype=None)
            self.CloseHandle = SimpleNamespace(argtypes=None, restype=None)
            loaded.append(self)

    monkeypatch.setattr(ctypes, "WinDLL", FakeWinDLL, raising=False)

    kernel = cleanup_module._windows_kernel()

    assert loaded == [kernel]
    assert (kernel.name, kernel.use_last_error) == ("kernel32", True)
    assert kernel.CreateFileW.argtypes == [
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    assert kernel.CreateFileW.restype is ctypes.c_void_p
    assert kernel.CloseHandle.argtypes == [ctypes.c_void_p]
    assert kernel.CloseHandle.restype is ctypes.c_int


def test_windows_handle_is_open_inside_the_block_and_closed_after(
    tmp_path: Path,
) -> None:
    kernel = Kernel()
    entry = tmp_path / "entry"

    with cleanup_module._windows_handle(entry, kernel.dll, PIN, 3):
        assert kernel.opened == [(entry, PIN, 3)]
        assert kernel.closed == []

    assert kernel.closed == [101]


def test_windows_handle_is_closed_when_the_block_fails(tmp_path: Path) -> None:
    kernel = Kernel()

    with (
        pytest.raises(ZeroDivisionError),
        cleanup_module._windows_handle(tmp_path / "entry", kernel.dll, PIN, 3),
    ):
        raise ZeroDivisionError

    assert kernel.closed == [101]


def test_windows_handle_raises_when_the_entry_cannot_be_opened(
    tmp_path: Path,
) -> None:
    kernel = Kernel(invalid=True)

    with (
        pytest.raises(OSError, match=r"Could not open the worktree entry|WinError"),
        cleanup_module._windows_handle(tmp_path / "entry", kernel.dll, PIN, 3),
    ):
        pytest.fail("the block must not run")

    assert kernel.closed == []


def test_windows_handle_reports_the_last_windows_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def last_error() -> int:
        return 5

    def win_error(code: int) -> OSError:
        return OSError(code, "the handle was refused")

    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "get_last_error", last_error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", win_error, raising=False)
    kernel = Kernel(invalid=True)

    with (
        pytest.raises(OSError, match="the handle was refused") as raised,
        cleanup_module._windows_handle(tmp_path / "entry", kernel.dll, PIN, 3),
    ):
        pytest.fail("the block must not run")

    assert raised.value.errno == 5
    assert kernel.closed == []


# --- remove_tree --------------------------------------------------------------------


def test_remove_tree_clears_folders_the_owner_cannot_write(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    make_file(victim / "locked" / "inner" / "f.txt")
    make_file(victim / "locked" / "g.txt")
    (victim / "locked" / "inner").chmod(0o500)
    (victim / "locked").chmod(0o500)

    remove_tree(victim)

    assert not victim.exists()


def test_remove_tree_on_windows_removes_every_entry_and_pins_each_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    make_tree(root)
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel)

    remove_tree(root)

    assert not root.exists()
    assert sorted(kernel.pinned()) == sorted(
        [
            root,
            root / "a.txt",
            root / "sub",
            root / "sub" / "b.txt",
            root / "sub" / "deeper",
            root / "sub" / "deeper" / "c.txt",
        ]
    )
    assert len(kernel.opened) == len(kernel.pinned())
    assert len(kernel.closed) == len(kernel.opened)


def test_remove_tree_on_windows_clears_a_read_only_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    make_tree(root)
    read_only = root / "sub" / "b.txt"
    os.chmod(read_only, stat.S_IREAD)
    windows_stand_in(monkeypatch, root, Kernel(), {read_only: READONLY})

    remove_tree(root)

    assert not root.exists()


def test_remove_tree_on_windows_refuses_a_read_only_file_with_other_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    first = make_file(root / "first.txt")
    second = root / "second.txt"
    os.link(first, second)
    windows_stand_in(monkeypatch, root, Kernel(), {first: READONLY, second: READONLY})

    with pytest.raises(WorktreeError, match="read-only file has other hard links"):
        remove_tree(root)

    assert first.read_text("ascii") == "data"
    assert second.read_text("ascii") == "data"


def test_remove_tree_on_windows_removes_a_link_without_entering_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    keep = make_file(outside / "keep.txt", "precious")
    root = tmp_path / "tree"
    make_file(root / "a.txt")
    link_out(root / "link", outside)
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel)

    remove_tree(root)

    assert not root.exists()
    assert keep.read_text("ascii") == "precious"
    assert all(entry.is_relative_to(root) for entry, _, _ in kernel.opened)


def test_remove_tree_on_windows_refuses_an_entry_added_since_the_inventory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    make_tree(root)
    inventory = inventory_of(root)
    make_file(root / "new.txt")
    windows_stand_in(monkeypatch, root, Kernel())

    with pytest.raises(EntryChangedError) as raised:
        remove_tree(root, inventory)

    assert str(raised.value) == (
        "An entry appeared or was replaced during removal: new.txt"
    )
    assert (root / "new.txt").exists()
    assert root.exists()


# --- probe_files --------------------------------------------------------------------


def test_probe_files_on_windows_probes_each_file_for_writers_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    make_tree(root)
    inventory = inventory_of(root)
    journal = tmp_path / "journal"
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel)

    probe_files(root, inventory, journal)

    files = {root / "a.txt", root / "sub" / "b.txt", root / "sub" / "deeper" / "c.txt"}
    probes = [
        (entry, sharing)
        for entry, access, sharing in kernel.opened
        if access == WRITE_PROBE
    ]
    assert sorted(probes) == sorted((entry, 7) for entry in files)
    assert len(kernel.closed) == len(kernel.opened)
    assert not journal.exists()
    assert not journal.with_suffix(".pending").exists()
    assert {p.name for p in root.rglob("*")} == {
        "a.txt",
        "sub",
        "b.txt",
        "deeper",
        "c.txt",
    }


def test_probe_files_on_windows_leaves_a_read_only_folder_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    make_file(root / "sub" / "f.txt")
    inventory = inventory_of(root)
    journal = tmp_path / "journal"
    kernel = Kernel()
    windows_stand_in(monkeypatch, root, kernel, {root / "sub": READONLY})

    probe_files(root, inventory, journal)

    assert not journal.exists()
    assert not journal.with_suffix(".pending").exists()
    assert (root / "sub" / "f.txt").read_text("ascii") == "data"
    probed = [entry for entry, access, _ in kernel.opened if access == WRITE_PROBE]
    assert probed == [root / "sub" / "f.txt"]


def test_probe_files_on_windows_records_a_read_only_file_while_it_is_writable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    ro = make_file(root / "ro.txt")
    os.chmod(ro, stat.S_IREAD)
    inventory = inventory_of(root)
    journal = tmp_path / "journal"
    seen: list[tuple[object, bool]] = []

    def watch(entry: Path, access: int, sharing: int) -> None:
        if access == WRITE_PROBE:
            record = cast("object", json.loads(journal.read_text("ascii")))
            seen.append((record, not is_read_only(entry)))

    kernel = Kernel(on_open=watch)
    windows_stand_in(monkeypatch, root, kernel, {ro: READONLY})
    try:
        probe_files(root, inventory, journal)

        assert seen == [(["ro.txt", os.lstat(ro).st_ino], True)]
        assert not journal.exists()
        assert not journal.with_suffix(".pending").exists()
        assert is_read_only(ro)
        assert len(kernel.closed) == len(kernel.opened)
    finally:
        make_writable(ro)


def test_probe_files_on_windows_restores_the_read_only_bit_when_the_probe_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    ro = make_file(root / "ro.txt")
    os.chmod(ro, stat.S_IREAD)
    inventory = inventory_of(root)
    journal = tmp_path / "journal"

    def refuse(entry: Path, access: int, sharing: int) -> None:
        if access == WRITE_PROBE:
            raise RuntimeError("a program has the file open")

    windows_stand_in(monkeypatch, root, Kernel(on_open=refuse), {ro: READONLY})
    try:
        with pytest.raises(RuntimeError, match="a program has the file open"):
            probe_files(root, inventory, journal)

        assert is_read_only(ro)
        assert not journal.exists()
    finally:
        make_writable(ro)


def test_probe_files_on_windows_refuses_a_read_only_file_with_other_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    first = make_file(root / "first.txt")
    second = root / "second.txt"
    os.link(first, second)
    inventory = inventory_of(root)
    journal = tmp_path / "journal"
    windows_stand_in(monkeypatch, root, Kernel(), {first: READONLY, second: READONLY})

    with pytest.raises(WorktreeError, match="read-only file has other hard links"):
        probe_files(root, inventory, journal)

    assert not journal.exists()
    assert not journal.with_suffix(".pending").exists()


def test_probe_files_does_nothing_off_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "tree"
    make_tree(root)
    kernel = Kernel()
    monkeypatch.setattr(cleanup_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(cleanup_module, "_windows_kernel", lambda: kernel.dll)

    probe_files(root, {}, tmp_path / "journal")

    assert kernel.opened == []
