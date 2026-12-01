import ctypes
import json
import os
import stat
import sys
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import cast

from .model import WorktreeError


def _reparse(info: os.stat_result) -> bool:
    return bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _long_path(path: Path) -> Path:
    name = str(path)
    if sys.platform != "win32" or name.startswith("\\\\?\\"):
        return path
    return Path(
        "\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name
    )


def _unprefixed(path: Path) -> Path:
    name = str(path)
    if sys.platform == "win32" and name.startswith("\\\\?\\"):
        tail = name[4:]
        return Path("\\\\" + tail[4:] if tail.startswith("UNC\\") else tail)
    return path


def gitdir_pointer(pointer: Path, folder: Path) -> Path | None:
    with pointer.open("rb") as stream:
        if stream.read(8) != b"gitdir: ":
            return None
        target = Path(os.fsdecode(stream.read().rstrip(b"\r\n")))
    return Path(os.path.normpath(_unprefixed(folder) / _unprefixed(target)))


def check_tree(
    root: Path, inventory: dict[str, int] | None = None, *, original: Path | None = None
) -> list[Path]:
    root = _long_path(root)
    if inventory is not None:
        inventory["."] = root.lstat().st_ino
    folders = [root]
    pending = [root]
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                path = Path(entry.path)
                info = path.lstat()
                if inventory is not None:
                    inventory[path.relative_to(root).as_posix()] = info.st_ino
                temporary = path.is_relative_to(root / ".tmp")
                if path.name.casefold() == ".git" and folder != root:
                    if not temporary:
                        raise WorktreeError(
                            "The worktree contains a nested repository."
                        )
                    if stat.S_ISREG(info.st_mode) and not _reparse(info):
                        # Absolute pointers still name the original checkout after the move.
                        checkout = _unprefixed(original or root)
                        gitdir = gitdir_pointer(
                            path, checkout / folder.relative_to(root)
                        )
                        if gitdir is not None and not gitdir.is_relative_to(
                            checkout / ".tmp"
                        ):
                            raise WorktreeError(
                                "Another worktree is registered inside the worktree."
                            )
                if stat.S_ISLNK(info.st_mode) or _reparse(info):
                    if os.name != "nt" and path.is_relative_to(root / ".venv"):
                        continue
                    if _reparse(info) and not (path.is_symlink() or path.is_junction()):
                        raise WorktreeError(
                            "The worktree contains an unsupported reparse point."
                        )
                    target = path.resolve()
                    if not target.is_relative_to(root) and not (
                        original and target.is_relative_to(_long_path(original))
                    ):
                        raise WorktreeError("A link points outside the worktree.")
                elif stat.S_ISDIR(info.st_mode):
                    if not temporary and all(
                        os.path.lexists(path / name)
                        for name in ("HEAD", "objects", "refs")
                    ):
                        raise WorktreeError(
                            "The worktree contains a nested repository."
                        )
                    folders.append(path)
                    pending.append(path)
    return folders


def move_aside(path: Path, aside: Path, folders: list[Path], deadline: float) -> None:
    while True:
        try:
            if os.name != "nt":
                for folder in folders:
                    mode = folder.lstat().st_mode
                    if stat.S_ISDIR(mode) and not mode & stat.S_IWUSR:
                        raise PermissionError("A worktree directory is read-only.")
            os.rename(path, aside)
            return
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise WorktreeError(
                    "The worktree could not be moved and remains whole and registered."
                ) from exc
            time.sleep(0.1)


def restore_tree(aside: Path, path: Path, journal: Path) -> None:
    deadline = time.monotonic() + 1
    while True:
        try:
            if os.path.lexists(path):
                raise FileExistsError(path)
            if journal.exists():
                _restore_readonly(aside, journal)
            os.rename(aside, path)
            return
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise WorktreeError(
                    f"The whole worktree is at {aside}. Start or finish will retry restoration to {path}."
                ) from exc
            time.sleep(0.1)


class EntryChangedError(WorktreeError):
    """An entry did not pass the pre-deletion inventory check."""


def _check_entry(inventory: dict[str, int] | None, name: str, inode: int) -> None:
    if inventory is not None and inventory.get(name) != inode:
        raise EntryChangedError(
            f"An entry appeared or was replaced during removal: {name}"
        )


def remove_tree(path: Path, inventory: dict[str, int] | None = None) -> None:
    if sys.platform == "win32":
        root = _long_path(path)
        _windows_entry(root, root, _windows_kernel(), inventory, journal=None)
    else:
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _remove_posix(path.name, fd, inventory, ".")
        finally:
            os.close(fd)


if sys.platform != "win32":

    def _remove_posix(
        name: str, parent: int, inventory: dict[str, int] | None, relative: str
    ) -> None:
        info = os.lstat(name, dir_fd=parent)
        _check_entry(inventory, relative, info.st_ino)
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(name, dir_fd=parent)
            return
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            current = os.fstat(fd)
            _check_entry(inventory, relative, current.st_ino)
            if current.st_mode & stat.S_IRWXU != stat.S_IRWXU:
                os.fchmod(fd, current.st_mode | stat.S_IRWXU)
            with os.scandir(fd) as entries:
                for entry in entries:
                    child = (
                        entry.name if relative == "." else f"{relative}/{entry.name}"
                    )
                    _remove_posix(entry.name, fd, inventory, child)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent)


def probe_files(path: Path, inventory: dict[str, int], journal: Path) -> None:
    if sys.platform == "win32":
        root = _long_path(path)
        _windows_entry(root, root, _windows_kernel(), inventory, journal=journal)


def _windows_kernel() -> ctypes.CDLL:
    windll = cast("type[ctypes.CDLL]", vars(ctypes)["WinDLL"])
    kernel = windll("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    create.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    return kernel


@contextmanager
def _windows_handle(
    path: Path, kernel: ctypes.CDLL, access: int, sharing: int
) -> Generator[None, None, None]:
    # OPEN_EXISTING, BACKUP_SEMANTICS and OPEN_REPARSE_POINT.
    handle = cast(
        "int | None",
        kernel.CreateFileW(str(path), access, sharing, None, 3, 0x02200000, None),
    )
    if handle == ctypes.c_void_p(-1).value:
        if sys.platform == "win32":
            raise ctypes.WinError(ctypes.get_last_error())
        raise OSError(f"Could not open the worktree entry {path.name}.")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def _restore_readonly(root: Path, journal: Path) -> None:
    # A crash can interrupt the temporary attribute change. Pin the recorded
    # path and verify its identity before restoring the bit on the same file.
    name, inode = json.loads(journal.read_text("ascii"))
    root = _long_path(root)
    path = root / name
    relative = path.relative_to(root)
    if ".." in relative.parts or path == root:
        raise WorktreeError("Invalid read-only restoration record.")
    kernel = _windows_kernel()
    with ExitStack() as stack:
        current = root
        for part in (".", *relative.parts):
            current /= part
            stack.enter_context(_windows_handle(current, kernel, 0x80000000, 3))
            info = current.lstat()
            if _reparse(info):
                raise WorktreeError("A read-only restoration path has been redirected.")
        info = path.lstat()
        if info.st_ino != inode or not stat.S_ISREG(info.st_mode):
            raise WorktreeError("The read-only file awaiting restoration was replaced.")
        os.chmod(path, stat.S_IREAD)
    journal.unlink()


def _windows_entry(
    path: Path,
    root: Path,
    kernel: ctypes.CDLL,
    inventory: dict[str, int] | None,
    *,
    journal: Path | None,
) -> None:
    remove = journal is None
    # Pin ancestors and the entry against replacement during the probe or scan.
    with _windows_handle(path, kernel, 0x80000000, 3):
        info = path.lstat()
        _check_entry(inventory, path.relative_to(root).as_posix(), info.st_ino)
        attributes: int = getattr(info, "st_file_attributes", 0)
        directory = bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
        if not (_reparse(info) or stat.S_ISLNK(info.st_mode)):
            readonly = bool(attributes & stat.FILE_ATTRIBUTE_READONLY)
            if readonly and (remove or not directory):
                if not directory and info.st_nlink > 1:
                    raise WorktreeError("A read-only file has other hard links.")
                if journal is not None:
                    pending = journal.with_suffix(".pending")
                    pending.write_text(
                        json.dumps([path.relative_to(root).as_posix(), info.st_ino]),
                        "ascii",
                    )
                    pending.replace(journal)
                os.chmod(path, stat.S_IWRITE)
            try:
                if directory:
                    with os.scandir(path) as entries:
                        for entry in entries:
                            _windows_entry(
                                Path(entry.path),
                                root,
                                kernel,
                                inventory,
                                journal=journal,
                            )
                elif not remove:
                    # FILE_WRITE_DATA detects mapped images. Share read, write and delete.
                    with _windows_handle(path, kernel, 2, 7):
                        pass
            finally:
                if readonly and not directory and journal is not None:
                    os.chmod(path, stat.S_IREAD)
                    journal.unlink()
    if remove:
        (os.rmdir if directory else os.unlink)(path)
