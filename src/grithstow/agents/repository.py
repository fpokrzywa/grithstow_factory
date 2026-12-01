import hashlib
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from grithstow.worktrees import GitWorktrees, Worktree, WorktreeError, manager
from grithstow.worktrees.process import decode, executable, run

from .model import AgentError

_CACHE_DIRS = frozenset({".ruff_cache", ".pytest_cache", ".mypy_cache"})
CACHE_LINK = "tool-cache-link:"

# S0-4 has no public inspection API. Bind the existing helpers in one place.
_git = vars(GitWorktrees)
_validate = cast("Callable[[GitWorktrees, Worktree], Path]", _git["_validate"])
_ready_file = cast("Callable[[GitWorktrees, Path], Path]", _git["_ready_file"])
_git_path = cast("Callable[[GitWorktrees, Path, str], Path]", _git["_git_path"])
_git_output = cast("Callable[..., bytes]", _git["_git_output"])
_lines = cast("Callable[..., list[str]]", _git["_lines"])
_helpers = vars(manager)
_protected = cast("Callable[[str], bool]", _helpers["_protected"])
_covers = cast("Callable[[str, tuple[str, bool]], bool]", _helpers["_covers"])
_relative = cast("Callable[[str], tuple[str, bool]]", _helpers["_relative"])

_INSPECT = ("-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false")


def _is_bytecode(name: str) -> bool:
    return os.path.normcase(name).endswith(".pyc")


def unexpected_paths(
    paths: tuple[str, ...], touches: tuple[str, ...], mode: str
) -> list[str]:
    scopes = tuple(_relative(name) for name in touches)
    return [
        path
        for path in paths
        if mode == "read_only"
        or _is_bytecode(path)
        or _protected(path)
        or not any(_covers(path, scope) for scope in scopes)
    ]


def _is_cache_file(name: str) -> bool:
    parts = name.split("/")
    if len(parts) == 1:
        return name == ".coverage" or name.startswith(".coverage.")
    return parts[0] in _CACHE_DIRS


def tracked_cache_paths(base: Path) -> set[Path]:
    args = ["ls-files", "-z", "--", *_CACHE_DIRS, ".coverage", ".coverage.*"]
    result = run(base, [executable("git", base), *_INSPECT, *args], timeout=60)
    if result.returncode:
        raise WorktreeError("Could not inspect tracked tool cache paths.")
    return {base / decode(name) for name in result.stdout.split(b"\0") if name}


def remove_tool_caches(base: Path, tracked: set[Path]) -> None:
    if base.resolve(strict=True) != base:
        raise WorktreeError("The story worktree is redirected.")

    def check_removal(path: Path) -> None:
        if (
            path.parent.resolve(strict=True) != path.parent
            or path.is_symlink()
            or path.is_junction()
        ):
            raise WorktreeError("The tool cache path is redirected.")

    def prune(path: Path) -> None:
        if path in tracked or path.is_symlink() or path.is_junction():
            return
        name = path.relative_to(base).as_posix()
        if _protected(name):
            return
        mode = path.lstat().st_mode
        if stat.S_ISREG(mode) and _is_cache_file(name) and not _is_bytecode(name):
            check_removal(path)
            path.unlink()
        elif stat.S_ISDIR(mode) and name.split("/", 1)[0] in _CACHE_DIRS:
            for child in path.iterdir():
                prune(child)
            if not any(path.iterdir()):
                check_removal(path)
                path.rmdir()

    for entry in base.iterdir():
        if entry.name in _CACHE_DIRS or _is_cache_file(entry.name):
            prune(entry)


def _cache_links(base: Path) -> dict[str, str]:
    # Git may descend into junctions or omit empty ones from its file listing.
    links: dict[str, str] = {}
    for directory, dirs, files in base.walk(follow_symlinks=False, on_error=_raise):
        for name in (*dirs, *files):
            path = directory / name
            relative = path.relative_to(base).as_posix()
            if _protected(relative):
                if name in dirs:
                    dirs.remove(name)
                continue
            if not (path.is_symlink() or path.is_junction()):
                continue
            if name in dirs:
                dirs.remove(name)
            if (
                relative in _CACHE_DIRS
                or name == "__pycache__"
                or _is_cache_file(relative)
                or (name.endswith(".pyc") and "__pycache__" in relative.split("/")[:-1])
            ):
                target = os.fsencode(os.readlink(path))
                links[relative] = CACHE_LINK + hashlib.sha256(target).hexdigest()
    return links


def _fingerprint(path: Path) -> str | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise AgentError("A protected file has an unexpected filesystem type.")
    with path.open("rb") as stream:
        return f"{mode}:{hashlib.file_digest(stream, 'sha256').hexdigest()}"


def _tracked_file(path: Path) -> str:
    # Git reports a deletion when a parent directory is replaced with a link.
    if path.parent.resolve() != path.parent:
        return "tracked:deleted"
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "tracked:deleted"
    if stat.S_ISLNK(mode):
        digest = hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    elif stat.S_ISREG(mode):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    elif stat.S_ISDIR(mode):
        return "tracked:directory"
    else:
        raise AgentError("A changed tracked file has an unexpected filesystem type.")
    return f"tracked:{mode}:{digest}"


def _files(base: Path) -> dict[str, str | None]:
    if base.is_symlink() or base.is_junction():
        raise AgentError("A protected directory is redirected.")
    try:
        base.lstat()
    except FileNotFoundError:
        return {}
    return {
        path.relative_to(base).as_posix(): _fingerprint(path)
        for directory, dirs, files in base.walk(follow_symlinks=False, on_error=_raise)
        for path in sorted(
            directory / name
            for name in (
                *files,
                *(name for name in dirs if (directory / name).is_junction()),
            )
        )
    }


def _raise(error: OSError) -> None:
    raise error


@dataclass(frozen=True, slots=True)
class Repository:
    worktrees: GitWorktrees
    worktree: Worktree
    common: Path
    checkout_git: Path
    hooks: Path

    @classmethod
    def open(cls, worktrees: GitWorktrees, worktree: Worktree) -> "Repository":
        path = _validate(worktrees, worktree)
        if not _ready_file(worktrees, path).is_file():
            raise AgentError("The story worktree has not been prepared.")
        args = ("rev-parse", "--path-format=absolute")
        common = Path(
            decode(_git_output(worktrees, path, *args, "--git-common-dir")).rstrip(
                "\r\n"
            )
        )
        checkout_git = Path(
            decode(_git_output(worktrees, path, *args, "--git-dir")).rstrip("\r\n")
        )
        hooks = _git_path(worktrees, path, "hooks")
        if not hooks.is_absolute():
            hooks = path / hooks
        return cls(worktrees, worktree, common, checkout_git, hooks)

    def metadata(self) -> dict[str, object]:
        path = self.worktree.path
        claude = path / ".claude"
        if claude.is_junction() or claude.is_symlink():
            raise AgentError("The .claude directory is redirected.")
        files = {
            ".git": path / ".git",
            "Git HEAD branch": self.checkout_git / "HEAD",
            "Git gitdir": self.checkout_git / "gitdir",
            "Git commondir": self.checkout_git / "commondir",
            "Git config": self.common / "config",
            "Git worktree config": self.checkout_git / "config.worktree",
            **{f".claude/{file.name}": file for file in claude.glob("settings*.json")},
        }
        return {
            **{name: _fingerprint(file) for name, file in files.items()},
            "Git hooks": _files(self.hooks),
            "Default Git hooks": _files(self.common / "hooks")
            if self.hooks != self.common / "hooks"
            else {},
        }

    def index_entries(self) -> str:
        index = self.checkout_git / "index"
        if not stat.S_ISREG(index.lstat().st_mode):
            raise AgentError("The Git index has an unexpected filesystem type.")
        entries = _git_output(
            self.worktrees, self.worktree.path, *_INSPECT, "ls-files", "-s", "-v", "-z"
        )
        return hashlib.sha256(entries).hexdigest()

    def refs(self) -> dict[str, str]:
        output = _git_output(
            self.worktrees,
            self.worktree.path,
            "for-each-ref",
            "--format=%(refname) %(objectname)",
        )
        return dict(tuple_line(line) for line in decode(output).splitlines())

    def has_staged_changes(self) -> bool:
        return bool(
            _lines(
                self.worktrees,
                self.worktree.path,
                *_INSPECT,
                "diff",
                "--cached",
                "--name-only",
                "-z",
            )
        )

    def files(self) -> dict[str, str]:
        path = self.worktree.path
        # Start with HEAD's entries and an empty stat cache. The child's index
        # (including assume-unchanged bits) cannot hide a tracked edit.
        with TemporaryDirectory() as temp:
            index = Path(temp) / "index"
            options = (
                *_INSPECT,
                "-c",
                f"core.hooksPath={temp}",
                "-c",
                "core.splitIndex=false",
                "-c",
                "core.sparseCheckout=false",
            )
            _git_output(
                self.worktrees, path, *options, "read-tree", "HEAD", index=index
            )
            tracked = _lines(
                self.worktrees,
                path,
                *options,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=none",
                "--name-only",
                "--no-renames",
                "-z",
                "HEAD",
                "--",
                index=index,
            )
        files = {name: _tracked_file(path / name) for name in tracked}
        untracked = _lines(
            self.worktrees, path, *_INSPECT, "ls-files", "--others", "-z"
        )
        cache_links = _cache_links(path)
        for name in untracked:
            if _protected(name) and not _is_bytecode(name):
                continue
            try:
                info = (path / name).lstat()
            except FileNotFoundError:
                continue
            if (
                _is_cache_file(name)
                and not _is_bytecode(name)
                and stat.S_ISREG(info.st_mode)
                and (path / name).parent.resolve() == (path / name).parent
            ):
                continue
            files[name] = (
                f"{info.st_mode}:{info.st_size}:{info.st_mtime_ns}:"
                f"{info.st_ctime_ns}:{info.st_ino}"
            )
        files.update(cache_links)
        return files

    def paths(self, noticed: tuple[str, ...], files: dict[str, str]) -> tuple[str, ...]:
        path = self.worktree.path
        eligible = set(
            _lines(
                self.worktrees,
                path,
                *_INSPECT,
                "ls-files",
                "--others",
                "--exclude-standard",
                "-z",
            )
        )
        return tuple(
            name
            for name in noticed
            if name in eligible or files.get(name, "").startswith("tracked:")
        )


def tuple_line(line: str) -> tuple[str, str]:
    name, _, value = line.partition(" ")
    return name, value
