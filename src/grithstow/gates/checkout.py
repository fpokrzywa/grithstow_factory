"""The commit under test: what the gates scan, and where its tests run.

A report certifies a commit, so every gate reads the blobs of HEAD from git, never the
files an agent or a test can change. The checkout itself is only compared with HEAD:
before the first gate and after the last one. Tests run in a throwaway clone. Messages
name a path and a reason; they never quote a file or what git printed.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from grithstow.gates.environment import Host
from grithstow.gates.models import Finding, GateError

LINK_MODE = "120000"
EXECUTABLE_MODE = "100755"
FILE_MODES = frozenset({"100644", EXECUTABLE_MODE})
# Local tool state that is never part of a diff. Skipped by the secret scan for
# untracked files only; a tracked file in such a folder is scanned like any other.
LOCAL_STATE = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        ".remember",
        "__pycache__",
        ".ruff_cache",
        ".mypy_cache",
        ".pytest_cache",
    }
)
_WINDOWS_UNSAFE = re.compile(r'[<>:"\\|?*\x00-\x1f]')
_WINDOWS_DEVICES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{name}{digit}" for name in ("COM", "LPT") for digit in "0123456789"}
)
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_SHOWN = 10

# Kind and SHA-256 of one tracked file on disk.
Digest = tuple[str, bytes]


class Git:
    """git with a clean environment; nothing in the checkout can make it run code.

    Only commands that run no filter, hook or helper are used on the checkout (no
    `status`: it would run the clean filters of the local config). A command that
    fails, or that succeeds with a warning, is an error: a warning means its output may
    be incomplete.
    """

    _SAFE_OPTIONS: tuple[str, ...] = (
        "--no-optional-locks",
        "-c",
        "core.quotepath=off",
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.untrackedCache=false",
        "-c",
        "core.longpaths=true",
        "-c",
        "protocol.version=2",
        "-c",
        "gc.auto=0",
        "-c",
        "maintenance.auto=false",
    )

    def __init__(self, host: Host) -> None:
        program = host.find("git")
        if program is None:
            raise GateError("git is not installed: tool missing")
        self.program = program
        # The profile stays: the owner's safe.directory entries live there.
        self.checkout_env = host.environment(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_ALLOW_PROTOCOL": "file",
                "GIT_OPTIONAL_LOCKS": "0",
            }
        )
        # For repositories the gates made themselves.
        self.own_env = host.environment(
            {
                **host.isolated_git(),
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_ALLOW_PROTOCOL": "file",
                "GIT_AUTHOR_NAME": "grithstow gates",
                "GIT_AUTHOR_EMAIL": "gates@localhost",
                "GIT_COMMITTER_NAME": "grithstow gates",
                "GIT_COMMITTER_EMAIL": "gates@localhost",
            }
        )

    def _call(
        self,
        root: Path,
        args: Sequence[str],
        stdin: bytes = b"",
        *,
        own: bool = False,
        extra: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        env = {**(self.own_env if own else self.checkout_env), **(extra or {})}
        try:
            return subprocess.run(
                [self.program, *self._SAFE_OPTIONS, "-C", str(root), *args],
                input=stdin,
                capture_output=True,
                env=env,
                check=False,
                timeout=600,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            reason = type(exc).__name__
            raise GateError(f"git {args[0]} did not run ({reason})") from exc

    def run(
        self,
        root: Path,
        *args: str,
        stdin: bytes = b"",
        own: bool = False,
        extra: Mapping[str, str] | None = None,
    ) -> bytes:
        proc = self._call(root, args, stdin, own=own, extra=extra)
        if proc.returncode != 0:
            raise GateError(f"git {args[0]} failed (exit {proc.returncode})")
        if proc.stderr.strip():
            raise GateError(
                f"git {args[0]} gave a warning, so its output may be incomplete"
            )
        return proc.stdout

    def listing(self, root: Path, *args: str) -> tuple[list[str], bool]:
        """NUL-separated paths, and whether git finished without a warning."""
        proc = self._call(root, args)
        if proc.returncode != 0:
            raise GateError(f"git {args[0]} failed (exit {proc.returncode})")
        return _split(proc.stdout), not proc.stderr.strip()

    def not_ignored(self, root: Path, names: Sequence[str]) -> list[str]:
        """The names that no ignore rule covers."""
        if not names:
            return []
        stdin = b"".join(_raw(name) + b"\0" for name in names)
        proc = self._call(root, ("check-ignore", "-z", "--stdin"), stdin)
        if proc.returncode not in (0, 1) or proc.stderr.strip():
            raise GateError(f"git check-ignore failed (exit {proc.returncode})")
        covered = set(_split(proc.stdout))
        return [name for name in names if name not in covered]

    def flag(
        self, root: Path, name: str, *, own: bool = False, default: str = "true"
    ) -> bool:
        """A boolean setting of a repository; `default` when it is not set."""
        words = ("config", "--type=bool", f"--default={default}", "--get", name)
        return self.run(root, *words, own=own).strip() != b"false"

    def ignores_case(self, root: Path, *, own: bool = False) -> bool:
        """How a repository matches names; git's own default is to heed case."""
        return self.flag(root, "core.ignoreCase", own=own, default="false")

    def new_repository(self, path: Path, *options: str) -> Path:
        """A bare repository of the gates' own, with no config of the checkout."""
        init = ("init", "-q", "--bare", "--template=", "-b", "gate")
        self.run(path.parent, *init, *options, str(path), own=True)
        return path

    def commit(self, root: Path, ref: str, *, own: bool = False) -> str:
        words = ("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        sha = self.run(root, *words, own=own).decode("utf-8", "replace").strip()
        if not _SHA.fullmatch(sha):
            raise GateError("git rev-parse printed no commit id")
        return sha

    def blob_at(self, root: Path, commit: str, rel: str) -> bytes | None:
        """The blob of one path in a commit; None when the path is not in it."""
        listed = self.run(root, "ls-tree", "-z", "--full-tree", commit, "--", rel)
        rows = [row for row in listed.split(b"\0") if row]
        if not rows:
            return None
        _mode, kind, sha = rows[0].split(b"\t", 1)[0].decode("ascii").split()
        if kind != "blob":
            raise GateError(f"{rel} is not a file in {commit[:12]}")
        return self.blobs(root, [sha])[sha]

    def blobs(
        self, root: Path, shas: Iterable[str], *, own: bool = False
    ) -> dict[str, bytes]:
        wanted = list(dict.fromkeys(shas))
        if not wanted:
            return {}
        raw = self.run(
            root,
            "cat-file",
            "--batch",
            stdin="".join(f"{sha}\n" for sha in wanted).encode("ascii"),
            own=own,
        )
        found: dict[str, bytes] = {}
        offset = 0
        for sha in wanted:
            end = raw.find(b"\n", offset)
            fields = raw[offset:end].decode("ascii", errors="replace").split()
            if end < 0 or len(fields) != 3 or fields[0] != sha or fields[1] != "blob":
                raise GateError(f"git object {sha} is missing or is not a file")
            size = int(fields[2])
            data = raw[end + 1 : end + 1 + size]
            if len(data) != size:
                raise GateError(f"git object {sha} is truncated")
            found[sha] = data
            offset = end + 1 + size + 1
        if offset != len(raw):
            raise GateError("git cat-file printed more than it was asked for")
        return found


@dataclass(frozen=True, slots=True)
class Entry:
    path: str
    mode: str
    sha: str


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _raw(path: str) -> bytes:
    return path.encode("utf-8", errors="surrogateescape")


def _split(raw: bytes) -> list[str]:
    """NUL-separated output of git as paths; GateError when it stops in mid-entry."""
    if raw and not raw.endswith(b"\0"):
        raise GateError("git printed an incomplete list")
    return [_text(item) for item in raw.split(b"\0") if item]


def _row(row: str, command: str) -> tuple[str, str, str, str]:
    """`a b c<TAB>path` as four strings."""
    meta, _, path = row.partition("\t")
    fields = meta.split(" ")
    if len(fields) != 3 or not path:
        raise GateError(f"git {command} printed an unreadable row")
    return fields[0], fields[1], fields[2], path


def printable_path(path: str) -> str:
    """The path as it goes into a report or a log: no raw bytes or control characters."""
    text = _raw(path).decode("utf-8", "replace")
    return "".join(char if char.isprintable() else "\ufffd" for char in text)


def local_path(root: Path, rel: str) -> Path:
    return root.joinpath(*rel.split("/"))


def _finding(rule: str, rel: str | None, message: str) -> Finding:
    path = None if rel is None else printable_path(rel)
    return Finding(rule=rule, path=path, line=None, message=message)


def _unreadable(rel: str, reason: str) -> Finding:
    return _finding("checkout.unreadable", rel, reason)


def _summary(findings: Sequence[Finding]) -> str:
    shown = [f"{item.path}: {item.message}" for item in findings[:_SHOWN]]
    more = len(findings) - len(shown)
    return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")


def _refusal(findings: Sequence[Finding]) -> GateError:
    unreadable = [item for item in findings if item.rule == "checkout.unreadable"]
    if unreadable:
        return GateError(f"unreadable: {_summary(unreadable)}", tuple(findings))
    return GateError(
        f"the checkout differs from HEAD: {_summary(findings)}", tuple(findings)
    )


def _require_none(findings: Sequence[Finding]) -> None:
    if findings:
        raise _refusal(findings)


def is_local_state(rel: str) -> bool:
    return any(part in LOCAL_STATE for part in rel.split("/"))


# Which files are text at HEAD --------------------------------------------------------

# What git never converts line endings of in an auto-detected text file: a NUL or
# another control character (but not tab, form feed, backspace or escape), or a CR that
# no LF follows.
_NOT_TEXT = re.compile(rb"[\x00-\x07\x0b\x0e-\x1a\x1c-\x1f\x7f]|\r(?!\n)")
# `crlf` is the old name of `text`, which git reads when `text` says nothing.
_ATTRIBUTES = ("text", "crlf", "eol")


def _attribute_values(raw: bytes, paths: Sequence[str]) -> dict[str, dict[str, str]]:
    """`path NUL name NUL value NUL` rows of check-attr as path -> name -> value."""
    fields = _split(raw) if raw else []
    if len(fields) != 3 * len(paths) * len(_ATTRIBUTES):
        raise GateError("git check-attr printed an unexpected number of fields")
    found: dict[str, dict[str, str]] = {}
    for number in range(0, len(fields), 3):
        path, name, value = fields[number : number + 3]
        found.setdefault(path, {})[name] = value
    if set(found) != set(paths) or any(
        tuple(names) != _ATTRIBUTES for names in found.values()
    ):
        raise GateError("git check-attr printed rows that were not asked for")
    return found


def _is_text(values: Mapping[str, str], blob: bytes) -> bool:
    """git's own verdict on one file, from the values git resolved; else the content's.

    A value git does not know says nothing, as in git.
    """
    for state in (values["text"], values["crlf"]):
        if state in ("set", "input"):
            return True
        if state == "unset":
            return False
        if state == "auto":
            return _NOT_TEXT.search(blob) is None
    return values["eol"] in ("lf", "crlf") or _NOT_TEXT.search(blob) is None


def attribute_repository(
    git: Git,
    root: Path,
    entries: Sequence[Entry],
    blobs: Mapping[str, bytes],
    work: Path,
) -> Path:
    """A bare repository of the gates' own whose index is HEAD's .gitattributes files.

    It has the checkout's object format and is written from the blobs already read:
    nothing of the checkout is opened, borrowed or fetched.
    """
    shown = git.run(root, "rev-parse", "--show-object-format")
    name = shown.decode("ascii", "replace").strip()
    path = git.new_repository(work / "attributes.git", f"--object-format={name}")
    wanted = [item for item in entries if item.path.split("/")[-1] == ".gitattributes"]
    shas = list(dict.fromkeys(item.sha for item in wanted))
    folder = path / "gitattributes"
    folder.mkdir()
    for number, sha in enumerate(shas):
        (folder / str(number)).write_bytes(blobs[sha])
    names = "".join(f"{folder.name}/{number}\n" for number in range(len(shas)))
    store = ("hash-object", "-w", "--no-filters", "--stdin-paths")
    written = git.run(path, *store, stdin=names.encode("ascii"), own=True)
    if written.decode("ascii", "replace").split() != shas:
        raise GateError("git hash-object gave a .gitattributes file another id")
    rows = "".join(f"{item.mode} {item.sha}\t{item.path}\0" for item in wanted)
    fill = ("update-index", "-z", "--add", "--index-info")
    git.run(path, *fill, stdin=_raw(rows), own=True)
    return path


def text_files(
    git: Git,
    repository: Path,
    entries: Sequence[Entry],
    blobs: Mapping[str, bytes],
    *,
    ignore_case: bool,
) -> frozenset[str]:
    """Files git treats as text at HEAD, as git itself says.

    `git check-attr --cached` reads the attributes from the index of `repository` (see
    attribute_repository) only: no working tree, no info/attributes (the repository has
    none), no system or global attributes file. Names match the way they do in the
    repository the files are from. Whatever git does not call text is compared byte for
    byte.
    """
    files = [entry for entry in entries if entry.mode in FILE_MODES]
    if not files:
        return frozenset()
    paths = [entry.path for entry in files]
    raw = git.run(
        repository,
        "check-attr",
        "--cached",
        "-z",
        "--stdin",
        *_ATTRIBUTES,
        stdin=b"".join(_raw(path) + b"\0" for path in paths),
        own=True,
        extra={
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "core.attributesFile",
            "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": "core.ignoreCase",
            "GIT_CONFIG_VALUE_1": "true" if ignore_case else "false",
        },
    )
    values = _attribute_values(raw, paths)
    return frozenset(
        entry.path for entry in files if _is_text(values[entry.path], blobs[entry.sha])
    )


# Tracked files on disk ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiskState:
    """One tracked path as it is on disk now."""

    kind: str  # "file", "executable" (where the platform has the bit), "link", "other"
    data: bytes

    @property
    def digest(self) -> Digest:
        return self.kind, hashlib.sha256(self.data).digest()


def _disk_state(path: Path) -> DiskState:
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode):
        return DiskState("link", os.fsencode(os.readlink(path)))
    if not stat.S_ISREG(mode):
        return DiskState("other", b"")
    executable = os.name != "nt" and bool(mode & stat.S_IXUSR)
    return DiskState("executable" if executable else "file", path.read_bytes())


def _linked_folders(root: Path, entries: Iterable[Entry]) -> list[Finding]:
    """Folders of tracked files that are links: what is below them is elsewhere."""
    folders = {
        entry.path.rsplit("/", depth)[0]
        for entry in entries
        for depth in range(1, entry.path.count("/") + 1)
    }
    found: list[Finding] = []
    for rel in sorted(folders):
        path = local_path(root, rel)
        if os.path.islink(path) or os.path.isjunction(path):
            found.append(_finding("checkout.modified", rel, "tracked folder is a link"))
    return found


def _read_disk(
    root: Path, entries: Sequence[Entry]
) -> tuple[dict[str, DiskState], list[Finding]]:
    """Every tracked file as it is on disk, and the ones that cannot be read."""
    states: dict[str, DiskState] = {}
    findings = _linked_folders(root, entries)
    for entry in entries:
        try:
            states[entry.path] = _disk_state(local_path(root, entry.path))
        except (FileNotFoundError, NotADirectoryError):
            findings.append(
                _finding("checkout.modified", entry.path, "tracked file is missing")
            )
        except OSError as exc:
            reason = f"cannot read tracked file ({type(exc).__name__})"
            findings.append(_unreadable(entry.path, reason))
    return states, findings


def _digests(states: Mapping[str, DiskState]) -> dict[str, Digest]:
    return {path: state.digest for path, state in states.items()}


def _is_heads(
    entry: Entry,
    state: DiskState,
    blob: bytes,
    *,
    modes: bool,
    links: bool,
    text: bool,
) -> bool:
    if entry.mode == LINK_MODE:
        if state.kind == "link":
            windows = os.name == "nt"  # writes the target with backslashes
            return blob == (state.data.replace(b"\\", b"/") if windows else state.data)
        # Without symbolic links git writes the target into a plain file.
        return not links and state.kind == "file" and state.data == blob
    wanted = "executable" if entry.mode == EXECUTABLE_MODE else "file"
    if state.kind not in ("file", "executable") or (modes and state.kind != wanted):
        return False
    return state.data == blob or (
        text and state.data.replace(b"\r\n", b"\n") == blob.replace(b"\r\n", b"\n")
    )


def compare_with_head(
    root: Path,
    entries: Sequence[Entry],
    blobs: Mapping[str, bytes],
    text: frozenset[str],
    *,
    modes: bool,
    links: bool,
) -> tuple[dict[str, DiskState], list[Finding]]:
    """The tracked files under `root`, and a finding for each that is not HEAD's.

    Files are read and compared byte for byte, so index flags that hide a change from
    git hide nothing here; the kind (regular, executable, link) counts as well. `modes`
    and `links` say whether this checkout has executable bits and symbolic links. CRLF
    for LF is accepted in a file of `text` (see text_files), where git converts it on
    checkout; any other file must match byte for byte.
    """
    states, findings = _read_disk(root, entries)
    for entry in entries:
        state = states.get(entry.path)
        if state is not None and not _is_heads(
            entry,
            state,
            blobs[entry.sha],
            modes=modes,
            links=links,
            text=entry.path in text,
        ):
            message = "tracked file differs from HEAD"
            findings.append(_finding("checkout.modified", entry.path, message))
    return states, findings


def _disk_changes(
    root: Path, entries: Sequence[Entry], before: Mapping[str, Digest]
) -> list[Finding]:
    """Tracked files under `root` that are not exactly what they were before."""
    states, findings = _read_disk(root, entries)
    for path, state in states.items():
        if state.digest != before.get(path):
            findings.append(_finding("checkout.modified", path, "tracked file changed"))
    return findings


def compare_index(raw: bytes, entries: Iterable[Entry]) -> list[Finding]:
    """Paths whose mode, content or presence in the index is not HEAD's.

    `raw` is `git ls-files --stage -z`. It shows a staged mode change, which no file
    system without an executable bit can.
    """
    wanted = {entry.path: {(entry.mode, entry.sha, "0")} for entry in entries}
    found: dict[str, set[tuple[str, str, str]]] = {}
    for row in _split(raw):
        mode, sha, stage, path = _row(row, "ls-files")
        found.setdefault(path, set()).add((mode, sha, stage))
    return [
        _finding("checkout.modified", path, "the index differs from HEAD")
        for path in sorted(wanted.keys() | found.keys())
        if found.get(path) != wanted.get(path)
    ]


def _read_index(git: Git, root: Path) -> bytes:
    return git.run(root, "ls-files", "--stage", "-z")


# Untracked files ---------------------------------------------------------------------


def _is_git_folder(name: str) -> bool:
    return (name.casefold() if os.name == "nt" else name) == ".git"


def _walk(root: Path, skipped: frozenset[str]) -> tuple[list[str], list[str]]:
    """Every file below `root` outside `skipped`, and the folders that cannot be read.

    Links are files here and are never followed. Git's own folders are left out, the
    top one and those of nested repositories.
    """
    files: list[str] = []
    unreadable: list[str] = []
    queue = [""]
    while queue:
        folder = queue.pop()
        try:
            with os.scandir(local_path(root, folder) if folder else root) as found:
                items = list(found)
            for item in items:
                rel = f"{folder}/{item.name}" if folder else item.name
                if _is_git_folder(item.name):
                    continue
                if item.is_dir(follow_symlinks=False) and not item.is_junction():
                    if rel not in skipped:
                        queue.append(rel)
                else:
                    files.append(rel)
        except OSError:
            unreadable.append(folder or ".")
    return files, unreadable


def list_untracked(git: Git, root: Path, entries: Iterable[Entry]) -> list[str]:
    """Untracked files that no ignore rule covers; GateError when one may be missing.

    git only warns about a folder it cannot read and leaves its files out. So the
    checkout is walked here too: a folder that cannot be read, or a file that git
    neither tracks nor lists nor ignores, is an error.
    """
    select = ("ls-files", "-z", "--others", "--exclude-standard")
    listed, quiet = git.listing(root, *select)
    ignored, quiet_too = git.listing(root, *select, "--ignored", "--directory")
    skipped = frozenset(item.rstrip("/") for item in ignored if item.endswith("/"))
    files, unreadable = _walk(root, skipped)
    blocked = [name for name in unreadable if name == "."]
    blocked += git.not_ignored(root, [name for name in unreadable if name != "."])
    _require_none([_unreadable(name, "cannot read this folder") for name in blocked])
    if not (quiet and quiet_too):
        message = "git could not list every untracked file"
        _require_none([_finding("checkout.unreadable", None, message)])
    same_case = os.name == "nt" and git.flag(root, "core.ignorecase")

    def key(name: str) -> str:
        return name.casefold() if same_case else name

    # A nested repository is listed as one folder; its files are untracked files.
    nested = tuple(key(item) for item in listed if item.endswith("/"))
    names = {item for item in listed if not item.endswith("/")}
    known = {key(entry.path) for entry in entries}
    known |= {key(item) for item in (*names, *ignored)}
    unknown: list[str] = []
    for name in files:
        if key(name) in known:
            continue
        if key(name).startswith(nested):  # never true for an empty tuple
            names.add(name)
        else:
            unknown.append(name)
    message = "git does not list this untracked file"
    _require_none(
        [_unreadable(name, message) for name in git.not_ignored(root, unknown)]
    )
    return sorted(names)


def _read_untracked(root: Path, rel: str) -> bytes:
    path = local_path(root, rel)
    reason = "untracked entry is not a regular file"
    try:
        mode = os.lstat(path).st_mode
        if stat.S_ISLNK(mode):
            return os.fsencode(os.readlink(path))
        if stat.S_ISREG(mode):
            return path.read_bytes()
    except OSError as exc:
        reason = f"cannot read untracked file ({type(exc).__name__})"
    raise _refusal([_unreadable(rel, reason)])


# The snapshot ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Snapshot:
    """HEAD's files as git stores them, plus the untracked files not ignored."""

    root: Path
    head: str
    entries: tuple[Entry, ...]
    blobs: Mapping[str, bytes]
    untracked: Mapping[str, bytes]
    disk: Mapping[str, Digest]
    index: bytes
    attributes: Path  # see attribute_repository

    def tracked(self) -> Iterator[tuple[str, bytes]]:
        for entry in self.entries:
            yield entry.path, self.blobs[entry.sha]

    def files(self) -> Iterator[tuple[str, bytes]]:
        yield from self.tracked()
        yield from self.untracked.items()

    def content(self, rel: str) -> bytes | None:
        """A tracked file of HEAD; None when HEAD has no such file."""
        for entry in self.entries:
            if entry.path == rel:
                return self.blobs[entry.sha]
        return None

    def known(self, rel: str) -> str | None:
        """`rel` as a report may show it when it is a file of this snapshot, else None.

        What a tool prints as a path may be anything; only a real path is repeated.
        """
        if rel in self.untracked or any(item.path == rel for item in self.entries):
            return printable_path(rel)
        return None

    def is_tracked(self, path: Path) -> bool:
        """True when a path on disk is a tracked file of this checkout, or a folder
        that holds one (the checkout's own top folder aside).
        """
        names = {
            os.path.normcase(entry.path.replace("/", os.sep)) for entry in self.entries
        }
        for candidate in (os.path.abspath(path), os.path.realpath(path)):
            for base in (os.path.abspath(self.root), os.path.realpath(self.root)):
                try:
                    rel = os.path.relpath(candidate, base)
                except ValueError:
                    continue  # another drive
                wanted = os.path.normcase(rel)
                if wanted in names or any(
                    name.startswith(wanted + os.sep) for name in names
                ):
                    return True
        return False


def read_entries(git: Git, root: Path, head: str) -> tuple[Entry, ...]:
    entries: list[Entry] = []
    for row in _split(git.run(root, "ls-tree", "-r", "-z", "--full-tree", head)):
        mode, _kind, sha, path = _row(row, "ls-tree")
        if mode not in FILE_MODES and mode != LINK_MODE:
            reason = "submodule or unknown entry, its content cannot be scanned"
            raise _refusal([_unreadable(path, reason)])
        entries.append(Entry(path=path, mode=mode, sha=sha))
    return tuple(entries)


def base_files(git: Git, root: Path, base: str) -> dict[str, str]:
    """Path -> blob id for the files of the base commit (submodules are not files)."""
    found: dict[str, str] = {}
    for row in _split(git.run(root, "ls-tree", "-r", "-z", "--full-tree", base)):
        _mode, kind, sha, path = _row(row, "ls-tree")
        if kind == "blob":
            found[path] = sha
    return found


def take_snapshot(git: Git, root: Path, head: str, work: Path) -> Snapshot:
    """Read HEAD and the untracked files; GateError unless the checkout equals HEAD."""
    if git.run(root, "rev-parse", "--show-cdup").strip():
        raise GateError("the worktree is not the top folder of a git checkout")
    entries = read_entries(git, root, head)
    blobs = git.blobs(root, (entry.sha for entry in entries))
    attributes = attribute_repository(git, root, entries, blobs, work)
    ignore_case = git.ignores_case(root)
    # Our own reads come first: a file that cannot be read is named here, before any
    # git command has to open the checkout.
    states, findings = compare_with_head(
        root,
        entries,
        blobs,
        text_files(git, attributes, entries, blobs, ignore_case=ignore_case),
        modes=os.name != "nt" and git.flag(root, "core.filemode"),
        links=os.name != "nt" and git.flag(root, "core.symlinks"),
    )
    _require_none(findings)
    index = _read_index(git, root)
    _require_none(compare_index(index, entries))
    untracked = {
        name: _read_untracked(root, name) for name in list_untracked(git, root, entries)
    }
    return Snapshot(
        root=root,
        head=head,
        entries=entries,
        blobs=blobs,
        untracked=untracked,
        disk=_digests(states),
        index=index,
        attributes=attributes,
    )


def changes_since(git: Git, snapshot: Snapshot) -> list[Finding]:
    """What changed in the checkout while the gates ran (nothing, normally)."""
    root = snapshot.root
    findings = _disk_changes(root, snapshot.entries, snapshot.disk)
    head = git.commit(root, "HEAD")
    if head != snapshot.head:
        message = f"HEAD moved from {snapshot.head[:12]} to {head[:12]}"
        findings.append(_finding("checkout.head_moved", None, message))
    if findings:
        return findings
    index = _read_index(git, root)
    if index != snapshot.index:
        findings.extend(compare_index(index, snapshot.entries))
    after = set(list_untracked(git, root, snapshot.entries))
    message = "an untracked file came or went while the gates ran"
    for name in sorted(after ^ set(snapshot.untracked)):
        findings.append(_finding("checkout.status_changed", name, message))
    return findings


# Scratch copies ----------------------------------------------------------------------


def _refuse_unsafe_name(rel: str) -> None:
    for part in rel.split("/"):
        unsafe = part in ("", ".", "..")
        if os.name == "nt" and not unsafe:
            unsafe = (
                _WINDOWS_UNSAFE.search(part) is not None
                or part[-1] in " ."
                or part.split(".")[0].rstrip().upper() in _WINDOWS_DEVICES
            )
        if unsafe:
            raise GateError(
                f"{printable_path(rel)} cannot be written on this platform, so it "
                "cannot be checked"
            )


def export_files(files: Iterable[tuple[str, bytes]], target: Path) -> Path:
    """Write files byte for byte; a symbolic link becomes a file with its target."""
    target.mkdir(parents=True, exist_ok=True)
    for rel, data in files:
        _refuse_unsafe_name(rel)
        path = local_path(target, rel)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as handle:
                handle.write(data)
        except OSError as exc:
            raise GateError(
                f"{printable_path(rel)} cannot be exported (two paths that differ only "
                f"in case, or a name this platform refuses; {type(exc).__name__})"
            ) from exc
    return target


class Workspace:
    """Scratch copies of one snapshot. Nothing here is shared with the checkout."""

    def __init__(
        self, host: Host, git: Git, snapshot: Snapshot, base_sha: str, work: Path
    ) -> None:
        self.host = host
        self.git = git
        self.snapshot = snapshot
        self.base_sha = base_sha
        self.work = work
        self.files = work / "files"
        self._tree: Path | None = None
        self._untracked: Path | None = None
        self._history: Path | None = None
        self._texts: Path | None = None
        self._clone: dict[str, Digest] = {}
        self._test_branch = "gate"
        self.sensitive_paths: set[str] = set()

    def base_files(self) -> dict[str, str]:
        if not self.base_sha:
            return {}
        return base_files(self.git, self.snapshot.root, self.base_sha)

    def change_metadata(self) -> list[tuple[str | None, bytes]]:
        root, git = self.snapshot.root, self.git
        branch = git.run(root, "branch", "--show-current")
        history = self.history()
        revision = (
            "refs/heads/base..refs/heads/gate" if self.base_sha else "refs/heads/gate"
        )
        messages = git.run(
            history,
            "log",
            "--no-notes",
            "--no-show-signature",
            "--format=%B",
            "-z",
            revision,
            "--",
            own=True,
        )
        paths = git.run(
            history,
            "log",
            "-z",
            "--format=",
            "--name-only",
            "--no-renames",
            "--diff-merges=separate",
            "--diff-filter=A",
            revision,
            "--",
            own=True,
        )
        return [
            (None, branch),
            *((None, part) for part in messages.split(b"\0") if part),
            *(
                (path.decode("utf-8", "surrogateescape"), path)
                for path in dict.fromkeys(paths.split(b"\0"))
                if path
            ),
        ]

    def tree(self) -> Path:
        """HEAD's files, for the linter, the type checker and the license gate."""
        if self._tree is None:
            self._tree = export_files(self.snapshot.tracked(), self.files / "tree")
        return self._tree

    def secret_candidates(self) -> list[tuple[str, bytes]]:
        """Untracked files that are not ignored and not local tool state."""
        return [
            (rel, data)
            for rel, data in self.snapshot.untracked.items()
            if not is_local_state(rel)
        ]

    def untracked(self) -> Path:
        if self._untracked is None:
            self._untracked = export_files(
                self.secret_candidates(), self.files / "untracked"
            )
        return self._untracked

    def history(self) -> Path:
        """A bare repository with HEAD and the base, without the checkout's config."""
        if self._history is None:
            root = self.snapshot.root
            shallow = self.git.run(root, "rev-parse", "--is-shallow-repository")
            if shallow.strip() != b"false":
                raise GateError("the checkout is shallow: its history is incomplete")
            path = self.git.new_repository(self.work / "history.git")
            refs = [f"+{self.snapshot.head}:refs/heads/gate"]
            if self.base_sha:
                refs.append(f"+{self.base_sha}:refs/heads/base")
            self.git.run(
                path,
                "fetch",
                "-q",
                "--no-tags",
                "--no-write-fetch-head",
                str(root),
                *refs,
            )
            self._history = path
        return self._history

    def added_lines(self, before: str, after: str) -> set[int]:
        """Line numbers of `after` that a diff against `before` adds."""
        if self._texts is None:
            self._texts = self.git.new_repository(self.work / "texts.git")
        shas = [
            self.git.run(
                self._texts,
                "hash-object",
                "-w",
                "--stdin",
                stdin=text.encode("utf-8", "replace"),
                own=True,
            )
            .decode("ascii")
            .strip()
            for text in (before, after)
        ]
        options = ("--no-ext-diff", "--no-textconv", "--no-color", "--text")
        diff = ("diff", *options, "--unified=0", *shas)
        raw = self.git.run(self._texts, *diff, own=True)
        added: set[int] = set()
        for hunk in _HUNK.finditer(raw):
            start, count = int(hunk[1]), int(hunk[2] or b"1")
            added.update(range(start, start + count))
        # The lines that were not added must all come from `before`.
        if after.count("\n") + 1 - len(added) > before.count("\n") + 1:
            raise GateError("git diff printed an incomplete result")
        return added

    def base_workspace(self) -> Workspace:
        history = self.history()
        root = self.snapshot.root
        entries = read_entries(self.git, root, self.base_sha)
        blobs = self.git.blobs(root, (entry.sha for entry in entries))
        work = self.work / "base"
        work.mkdir()
        snapshot = Snapshot(
            root=root,
            head=self.base_sha,
            entries=entries,
            blobs=blobs,
            untracked={},
            disk={},
            index=b"",
            attributes=attribute_repository(self.git, root, entries, blobs, work),
        )
        base = Workspace(self.host, self.git, snapshot, "", work)
        base._history = history
        base._test_branch = "base"
        return base

    def test_checkout(self) -> Path:
        """A clone of HEAD for the tests: no remote, no link to the checkout."""
        history = self.history()
        path = self.work / "t"
        options = ("core.autocrlf=false", "core.eol=lf", "core.longpaths=true")
        self.git.run(
            self.work,
            "clone",
            "-q",
            "--no-local",
            "--no-tags",
            "--template=",
            "--single-branch",
            "-b",
            self._test_branch,
            *(word for option in options for word in ("-c", option)),
            str(history),
            str(path),
            own=True,
        )
        self.git.run(path, "remote", "remove", "origin", own=True)
        # What git found out about this file system when it made the clone.
        snapshot = self.snapshot
        ignore_case = self.git.ignores_case(path, own=True)
        states, wrong = compare_with_head(
            path,
            snapshot.entries,
            snapshot.blobs,
            text_files(
                self.git,
                snapshot.attributes,
                snapshot.entries,
                snapshot.blobs,
                ignore_case=ignore_case,
            ),
            modes=os.name != "nt" and self.git.flag(path, "core.filemode", own=True),
            links=os.name != "nt" and self.git.flag(path, "core.symlinks", own=True),
        )
        wrong += self._index_changes(path)
        if wrong:
            raise GateError(f"the test clone is not HEAD: {_summary(wrong)}")
        self._clone = _digests(states)
        return path

    def _index_changes(self, path: Path) -> list[Finding]:
        """The clone's index against HEAD, read through our own repository.

        So nothing a test wrote to the clone's config plays a part; an index that is
        gone is different everywhere.
        """
        index = {"GIT_INDEX_FILE": str(path / ".git" / "index")}
        raw = self.git.run(
            self.history(), "ls-files", "--stage", "-z", own=True, extra=index
        )
        return compare_index(raw, self.snapshot.entries)

    def changed_in(self, path: Path) -> list[Finding]:
        """Tracked files, index entries or HEAD of the test clone that changed."""
        findings: dict[str | None, Finding] = {}
        changes = _disk_changes(path, self.snapshot.entries, self._clone)
        for item in [*changes, *self._index_changes(path)]:
            findings.setdefault(item.path, item)
        head = self.git.commit(path, "HEAD", own=True)
        if head != self.snapshot.head:
            message = f"HEAD of the test clone is {head[:12]}"
            findings[None] = _finding("checkout.head_moved", None, message)
        return list(findings.values())
