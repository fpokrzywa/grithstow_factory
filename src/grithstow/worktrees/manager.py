import errno
import json
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from uuid import uuid4

from grithstow.tickets import TicketError
from grithstow.tickets.validation import check_id

from .cleanup import (
    EntryChangedError,
    check_tree,
    gitdir_pointer,
    move_aside,
    probe_files,
    remove_tree,
    restore_tree,
)
from .config import PROJECT_REMOTES
from .model import Worktree, WorktreeError
from .process import decode, executable, run

_DROPPINGS = frozenset({".git", ".remember", ".claude", ".codex", ".tmp", ".venv"})


def _present(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _check_pointer(folder: Path, registration: Path) -> None:
    pointer = folder / ".git"
    if _present(pointer) and (
        not stat.S_ISREG(pointer.lstat().st_mode)
        or gitdir_pointer(pointer, folder) != registration
    ):
        raise WorktreeError("The unfinished checkout belongs to another registration.")


def _relative(value: str) -> tuple[str, bool]:
    value = value.replace("\\", "/")
    folder = value.endswith("/")
    name = value.removesuffix("/")
    if any(part in {"", ".", ".."} for part in name.split("/")) or any(
        char in name for char in ":\x00"
    ):
        raise WorktreeError("Expected a relative worktree path without traversal.")
    return name, folder


def _covers(path: str, scope: tuple[str, bool]) -> bool:
    name, folder = scope
    return path.startswith(name + "/") if folder else path == name


def _protected(path: str) -> bool:
    return any(part.rstrip(" .").casefold() in _DROPPINGS for part in path.split("/"))


def _github_repo(url: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9._:/@~-]+", url):
        return None
    url = url.lower()
    if "://" in url:
        try:
            parsed = urlsplit(url)
            ports = {"https": 443, "ssh": 22}
            if parsed.scheme not in ports or parsed.port not in (
                None,
                ports[parsed.scheme],
            ):
                return None
            host, path = parsed.hostname, parsed.path.removeprefix("/")
            if parsed.password is not None or (
                parsed.scheme == "https" and parsed.username
            ):
                return None
        except ValueError:
            return None
    else:
        host, separator, path = url.partition(":")
        if not separator:
            return None
        host = host.rsplit("@", 1)[-1]
        path = path.removeprefix("/")
    if host != "github.com":
        return None
    return path.rstrip("/").removesuffix(".git")


class GitWorktrees:
    def __init__(
        self,
        repo: Path,
        *,
        project: str,
        work_root: Path,
        base_ref: str,
        python: str | Path | None = None,
        sync: Callable[[Path], None] | None = None,
        temp_roots: Sequence[Path] | None = None,
    ) -> None:
        self.repo = repo.resolve()
        self.project = project
        self.work_root = work_root
        self.base_ref = base_ref
        self._python = python
        self._sync = sync
        self._temp_roots = temp_roots
        self._git = executable("git", self.repo)

    def _git_output(
        self,
        cwd: Path,
        *args: str,
        index: Path | None = None,
        input_data: bytes | None = None,
    ) -> bytes:
        command = iter(args)
        subcommand = next(command)
        while subcommand.startswith("-"):
            if subcommand == "-c":
                next(command)
            subcommand = next(command)
        result = run(
            cwd,
            [
                self._git,
                "-c",
                "core.sshCommand=ssh -o BatchMode=yes",
                "-c",
                "credential.helper=",
                *args,
            ],
            timeout=120,
            index=index,
            input_data=input_data,
            process_tree=subcommand == "push",
            operation=f"Git {subcommand}",
        )
        if result.returncode != 0:
            raise WorktreeError(f"Git could not complete {subcommand}.")
        return result.stdout

    def _lines(self, cwd: Path, *args: str, index: Path | None = None) -> list[str]:
        return [
            decode(item)
            for item in self._git_output(cwd, *args, index=index).split(b"\0")
            if item
        ]

    def _root(self) -> Path:
        if not self.work_root.is_absolute():
            raise WorktreeError("The work root must be absolute.")
        root = self.work_root.resolve()
        temps = self._temp_roots
        if temps is None:
            temps = (Path(tempfile.gettempdir()),)
            if os.name == "nt":
                temps += (Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "Temp",)
                if local := os.environ.get("LOCALAPPDATA"):
                    temps += (Path(local) / "Temp",)
        if any(root.is_relative_to(temp.resolve()) for temp in temps):
            raise WorktreeError("The work root is in a temporary directory.")
        if any(_present(parent / ".git") for parent in (root, *root.parents)):
            raise WorktreeError("The work root is inside a Git checkout.")
        return root

    def _path(self, project: str, story_id: str) -> Path:
        if (
            project != self.project
            or not re.fullmatch(r"[A-Za-z0-9_-]+", project)
            or PureWindowsPath(project).is_reserved()
        ):
            raise WorktreeError("Invalid project for this checkout.")
        try:
            check_id(story_id, self.repo, "story_id")
        except TicketError as exc:
            raise WorktreeError("Invalid story ID.") from exc
        path = self._root() / project / story_id
        if path.parent.resolve() != path.parent:
            raise WorktreeError(
                "The worktree path passes through a redirected directory."
            )
        if path.resolve() != path or path.is_symlink() or path.is_junction():
            moved = [*path.parent.glob(f".removing-{story_id}-*")]
            checking = path.with_name(f".checking-{story_id}")
            if _present(checking):
                moved.append(checking)
            raise WorktreeError(
                f"The worktree path {path} is redirected. " + " ".join(map(str, moved))
            )
        if _present(path.parent / ".git"):
            raise WorktreeError("The project folder is inside a Git checkout.")
        return path

    def _registered(self) -> list[Path]:
        return [
            Path(line.removeprefix("worktree "))
            for line in self._lines(self.repo, "worktree", "list", "--porcelain", "-z")
            if line.startswith("worktree ")
        ]

    def _branch(self, path: Path, branch: str) -> None:
        top = Path(
            decode(self._git_output(path, "rev-parse", "--show-toplevel")).rstrip(
                "\r\n"
            )
        )
        actual = self._git_output(path, "symbolic-ref", "--quiet", "HEAD").strip()
        if top.resolve() != path or actual != f"refs/heads/{branch}".encode():
            raise WorktreeError("The checkout is not on the expected story branch.")
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        if self._git_output(path, *common) != self._git_output(self.repo, *common):
            raise WorktreeError("The checkout belongs to another repository.")

    def _git_path(self, path: Path, name: str) -> Path:
        output = self._git_output(
            path, "rev-parse", "--path-format=absolute", "--git-path", name
        )
        return Path(decode(output).rstrip("\r\n"))

    def _ready_file(self, path: Path) -> Path:
        return self._git_path(path, "grithstow-ready")

    def _assigned_path(self, wt: Worktree) -> Path:
        path = self._path(wt.project, wt.story_id)
        if (
            wt.path != path
            or wt.branch != f"story/{wt.story_id}"
            or wt.base_ref != self.base_ref
        ):
            raise WorktreeError(
                "Expected a registered story worktree at its assigned path."
            )
        return path

    def _validate(self, wt: Worktree) -> Path:
        path = self._assigned_path(wt)
        if path not in self._registered()[1:] or not path.is_dir():
            raise WorktreeError(
                "Expected a registered story worktree at its assigned path."
            )
        self._branch(path, wt.branch)
        return path

    def start(self, project: str, story_id: str, touches: tuple[str, ...]) -> Worktree:
        try:
            return self._start(project, story_id, touches)
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, WorktreeError):
                raise
            raise WorktreeError("Could not prepare the story worktree.") from exc

    def _start(self, project: str, story_id: str, touches: tuple[str, ...]) -> Worktree:
        path = self._path(project, story_id)
        branch = f"story/{story_id}"
        self._recover_removal(path, branch)
        ready: Path | None = None
        if _present(path):
            if path not in self._registered()[1:] or not path.is_dir():
                raise WorktreeError(
                    "The assigned folder is not a registered story worktree."
                )
            registration = self._registration(path, branch)
            ready = registration / "grithstow-ready"
            if _present(ready):
                self._branch(path, branch)
            elif not (
                _present(ready.with_suffix(".pending"))
                and self._check_unfinished(registration, branch, path, retry_sync=True)
            ):
                self._remove_checkout(path, branch, registration)
                ready = None
        if ready is not None and _present(ready):
            base_sha = ready.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base_sha):
                raise WorktreeError("The registered worktree has no valid sync record.")
            self._exclude_droppings()
        else:
            base_sha = self._revision(
                self.repo, f"refs/heads/{self.base_ref}^{{commit}}"
            )
            uv = executable("uv", self.repo) if self._sync is None else None
            self._exclude_droppings()
            if ready is None:
                self._add_worktree(path, branch, base_sha)
                ready = self._ready_file(path)
            pending = ready.with_suffix(".pending")
            if not _present(ready.parent / "logs" / "HEAD"):
                (ready.parent / "grithstow-sync-tip").write_text(
                    self._revision(path, "HEAD") + "\n", encoding="ascii"
                )
            pending.write_text(base_sha + "\n", encoding="ascii")
            self._prepare(path, uv)
            pending.replace(ready)
        return Worktree(
            project=project,
            story_id=story_id,
            path=path,
            branch=branch,
            base_ref=self.base_ref,
            base_sha=base_sha,
            touches=touches,
        )

    def _revision(self, cwd: Path, ref: str) -> str:
        return decode(
            self._git_output(cwd, "rev-parse", "--verify", "--end-of-options", ref)
        ).strip()

    def _add_worktree(self, path: Path, branch: str, base_sha: str) -> None:
        refs = self._git_output(
            self.repo, "for-each-ref", "--format=%(refname)", "refs/heads"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        args = ["worktree", "add"]
        if f"refs/heads/{branch}".encode() in refs.splitlines():
            args.extend(("--", str(path), branch))
        else:
            args.extend(("-b", branch, "--", str(path), base_sha))
        self._git_output(self.repo, *args)

    def _check_unfinished(
        self,
        registration: Path,
        branch: str,
        path: Path | None,
        *,
        retry_sync: bool = False,
        inventory: dict[str, int] | None = None,
    ) -> bool:
        index = registration / "index"
        head = registration / "HEAD"
        if path is not None:
            _check_pointer(path, registration)
        if inventory is None:
            inventory = {}
            if path is not None:
                check_tree(path, inventory)
        if (
            not _present(index)
            and inventory.keys() <= {".", ".git"}
            and (
                not _present(head)
                or head.read_bytes().strip() in (b"0" * 40, b"0" * 64)
            )
        ):
            return False

        tip = self._revision(self.repo, f"refs/heads/{branch}^{{commit}}")
        # The initial worktree HEAD reflog entry records the checkout tip even
        # when reusing an existing story branch or when the base later moves.
        log = registration / "logs" / "HEAD"
        if _present(log):
            with log.open("rb") as stream:
                first = stream.readline().split()
            at_start = first[:2] in (
                [b"0" * len(tip), tip.encode()],
                [tip.encode(), tip.encode()],  # first entry can be the checkout reset
            )
        elif _present(sync_tip := registration / "grithstow-sync-tip"):
            at_start = tip == sync_tip.read_text("ascii").strip()
        else:
            at_start = tip == self._revision(self.repo, f"refs/heads/{self.base_ref}")
        if not at_start:
            raise WorktreeError("The unfinished worktree has commits.")

        cwd = path if path is not None else self.repo
        options = [
            f"--git-dir={registration}",
            f"--work-tree={cwd}",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.untrackedCache=false",
            "-c",
            "core.sparseCheckout=false",
            "-c",
            "core.longpaths=true",
        ]
        if _present(index) and self._git_output(
            cwd,
            *options,
            "diff-index",
            "--cached",
            "--name-only",
            "-z",
            "--ita-visible-in-index",
            tip,
            "--",
        ):
            raise WorktreeError("The unfinished checkout contains staged changes.")
        if path is None:
            return False
        pointer = path / ".git"
        tracked = set(self._lines(self.repo, "ls-tree", "-rz", "--name-only", tip))
        ignored = set(
            self._lines(
                cwd,
                *options,
                "ls-files",
                "-z",
                "--others",
                "--ignored",
                "--exclude-standard",
            )
        )
        droppings: frozenset[str] = (
            _DROPPINGS - {".git"} if _present(pointer) else frozenset()
        )
        for name in inventory.keys() - tracked - ignored - {".", ".git"}:
            parts = Path(name).parts
            if any(os.path.normcase(part) in droppings for part in parts[:-1]):
                continue
            target = path / name
            if target.is_dir() and not target.is_symlink() and not target.is_junction():
                continue
            # A supplied lockfile can be used in place after a failed offline sync.
            if (
                retry_sync
                and self._sync is None
                and name == "uv.lock"
                and target.resolve() == target
            ):
                continue
            raise WorktreeError("The unfinished checkout contains untracked files.")

        # Compare with a pristine index. The real one may be absent, locked,
        # or have flags that hide a working-tree change from status.
        with tempfile.TemporaryDirectory(dir=registration) as temporary:
            alternate = Path(temporary) / "index"
            self._git_output(cwd, *options, "read-tree", tip, index=alternate)
            changed = self._lines(
                cwd,
                *options,
                "diff",
                "--no-ext-diff",
                "--no-renames",
                "--name-only",
                "-z",
                tip,
                "--",
                index=alternate,
            )
            complete = True
            for name in changed:
                target = path / name
                if not _present(target):
                    complete = False
                    continue
                if (
                    not stat.S_ISREG(target.lstat().st_mode)
                    or target.resolve() != target
                ):
                    raise WorktreeError(
                        "A tracked path in the unfinished checkout was replaced."
                    )
                expected = self._git_output(
                    cwd, *options, "cat-file", "--filters", f"{tip}:{name}"
                )
                actual = target.read_bytes()
                if actual != expected:
                    complete = False
                if not expected.startswith(actual):
                    raise WorktreeError(
                        "The unfinished checkout contains a tracked edit."
                    )
        return (
            complete
            and _present(pointer)
            and _present(index)
            and not _present(registration / "index.lock")
            and not _present(registration / "locked")
            and (registration / "HEAD").read_bytes().strip()
            == f"ref: refs/heads/{branch}".encode()
        )

    def _exclude_droppings(self) -> None:
        path = self._git_path(self.repo, "info/exclude")
        original = path.read_bytes() if _present(path) else b""
        missing = [
            pattern
            for pattern in (b".tmp/", b".claude/", b".codex/", b".remember/")
            if pattern not in original.splitlines()
        ]
        if missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("ab") as stream:
                if original and not original.endswith(b"\n"):
                    stream.write(b"\n")
                stream.write(b"\n".join(missing) + b"\n")

    def _prepare(self, path: Path, uv: str | None) -> None:
        if self._sync is not None:
            try:
                self._sync(path)
            except Exception as exc:
                raise WorktreeError("Dependency sync failed for the worktree.") from exc
        elif uv is not None:
            command = [uv, "sync", "--frozen", "--offline", "--no-python-downloads"]
            if self._python is not None:
                command.extend(("--python", str(self._python)))
            if run(path, command, timeout=300).returncode != 0:
                raise WorktreeError("Offline dependency sync failed for the worktree.")

    def _registration(self, path: Path, branch: str) -> Path:
        common = Path(
            decode(
                self._git_output(
                    self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
                )
            ).rstrip("\r\n")
        )
        matches: list[Path] = []
        for entry in (common / "worktrees").iterdir():
            if entry.resolve() != entry or not entry.is_dir():
                continue
            gitdir = entry / "gitdir"
            if not gitdir.is_file() or gitdir.is_symlink():
                continue
            target = Path(decode(gitdir.read_bytes()).rstrip("\r\n"))
            if not target.is_absolute():
                target = Path(os.path.abspath(entry / target))
            if target == path / ".git":
                matches.append(entry)
        if not matches:
            # Before writing gitdir, Git has only reserved the directory name.
            reserved = common / "worktrees" / path.name
            if (
                reserved.resolve() == reserved
                and reserved.is_dir()
                and {item.name for item in reserved.iterdir()} == {"locked"}
            ):
                matches.append(reserved)
        if len(matches) != 1:
            raise WorktreeError(
                "Could not identify exactly one registration for the story."
            )
        registration = matches[0]
        head = registration / "HEAD"
        unfinished = not _present(registration / "grithstow-ready")
        value = None
        if _present(head):
            if not stat.S_ISREG(head.lstat().st_mode):
                raise WorktreeError("The registration HEAD is not a regular file.")
            value = head.read_bytes().rstrip(b"\r\n")
        if value != f"ref: refs/heads/{branch}".encode() and not (
            unfinished
            and (
                value in (b"0" * 40, b"0" * 64)
                or (value is None and not _present(registration / "index"))
            )
        ):
            raise WorktreeError("The registration is not on the expected story branch.")
        lock = registration / "locked"
        if _present(lock) and not (
            unfinished
            and not lock.is_symlink()
            and lock.read_bytes()
            in (b"initializing", b"initializing\n", b"initializing\r\n")
        ):
            raise WorktreeError("The worktree registration is locked.")
        return registration

    def _recover_removal(self, path: Path, branch: str) -> bool:
        checking = path.with_name(f".checking-{path.name}")
        if _present(path) and _present(checking):
            raise WorktreeError(
                f"The restoration path {path} is occupied. Moved folder: {checking}."
            )
        listed = self._registered()
        if path not in listed[1:]:
            if any(item.is_relative_to(path) for item in listed):
                raise WorktreeError("Another worktree is registered at the story path.")
            reserved = self._git_path(self.repo, f"worktrees/{path.name}")
            registration = None
            if _present(reserved) and not _present(reserved / "gitdir"):
                registration = self._registration(path, branch)
                if _present(path / ".git"):
                    self._remove_checkout(path, branch, registration)
                    return True
            if _present(path):
                path.rmdir()  # Only an empty unregistered folder can be recovered.
            elif registration is None:
                return False
            if registration is not None:
                self._forget_registration(registration)
            return True
        registration = self._registration(path, branch)
        records = [
            entry
            for entry in registration.glob(f".removing-{path.name}-*")
            if re.fullmatch(
                r"[0-9a-f]{32}", entry.name.removeprefix(f".removing-{path.name}-")
            )
        ]
        if _present(checking):
            if checking.resolve() != checking or (
                _present(registration / "grithstow-ready")
                and self._git_path(checking, "HEAD") != registration / "HEAD"
            ):
                raise WorktreeError(
                    "Could not verify the worktree awaiting restoration."
                )
            _check_pointer(checking, registration)
            for record in records:
                if _present(path.with_name(record.name)):
                    raise WorktreeError(
                        f"Conflicting removal records for {path} and {checking}."
                    )
                # A crash between writing the inventory and the final rename.
                record.unlink()
            restore_tree(checking, path, registration / "grithstow-probe-readonly")
            return False

        if not _present(path):
            if not _present(registration / "grithstow-ready"):
                self._check_unfinished(registration, branch, None)
            if not records:
                # Older factory moves had no inventory. Keep their contents.
                prefix = f".removing-{path.name}-"
                legacy = [
                    aside
                    for aside in path.parent.glob(f"{prefix}*")
                    if re.fullmatch(r"[0-9a-f]{32}", aside.name.removeprefix(prefix))
                ]
                if len(legacy) > 1:
                    raise WorktreeError(
                        f"Ambiguous removal folders for {path}: {', '.join(map(str, legacy))}."
                    )
                if legacy:
                    record = registration / legacy[0].name
                    record.write_text("{}", "ascii")
                    records.append(record)
        if len(records) > 1:
            folders = ", ".join(str(path.with_name(record.name)) for record in records)
            raise WorktreeError(f"Ambiguous removal folders for {path}: {folders}.")
        for record in records:
            aside = path.with_name(record.name)
            if _present(path):
                raise WorktreeError(
                    f"The removal path {path} is occupied. Moved folder: {aside}."
                )
            if any(item.is_relative_to(aside) for item in self._registered()):
                raise WorktreeError(
                    "Another worktree is registered at the removal path."
                )
            inventory: dict[str, int] = json.loads(record.read_text("ascii"))
            if type(inventory) is not dict:
                raise WorktreeError(f"The removal inventory for {aside} is invalid.")
            self._complete_removal(path, aside, registration, inventory)
            return True
        if _present(path):
            return False
        self._forget_registration(registration)
        if _present(path):
            raise WorktreeError(
                f"The path {path} reappeared while removing registration {registration}."
            )
        return True

    def _complete_removal(
        self, path: Path, aside: Path, registration: Path, inventory: dict[str, int]
    ) -> None:
        kept = aside.with_name(aside.name.replace(".removing-", ".preserved-", 1))
        if _present(aside):
            try:
                remove_tree(aside, inventory)
            except (EntryChangedError, OSError) as exc:
                # A late entry can also arrive after scandir but before rmdir.
                if isinstance(exc, OSError) and exc.errno != errno.ENOTEMPTY:
                    raise
                if _present(kept):
                    raise WorktreeError(
                        f"Cannot preserve {aside}: {kept} is occupied."
                    ) from exc
                os.rename(aside, kept)
        try:
            self._forget_registration(registration)
        except (OSError, WorktreeError) as exc:
            if _present(kept):
                raise WorktreeError(
                    f"Files were kept at {kept} while retiring {registration} for {path}."
                ) from exc
            raise
        if _present(path):
            raise WorktreeError(
                f"The removal path {path} is occupied. Moved folder: {kept if _present(kept) else aside}."
            )
        if _present(kept):
            raise WorktreeError(f"Files were kept at {kept}.")

    @staticmethod
    def _forget_registration(registration: Path) -> None:
        # Move metadata out of Git's registration directory before removing it.
        retired = registration.parent.parent / f".removing-registration-{uuid4().hex}"
        os.rename(registration, retired)
        remove_tree(retired)

    def finish(self, wt: Worktree) -> None:
        try:
            path = self._assigned_path(wt)
            if self._recover_removal(path, wt.branch):
                return
            if path not in self._registered()[1:] or not path.is_dir():
                raise WorktreeError(
                    "Expected a registered story worktree at its assigned path."
                )
            self._remove_checkout(path, wt.branch, self._registration(path, wt.branch))
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, WorktreeError):
                raise
            raise WorktreeError("Could not safely remove the story worktree.") from exc

    def _remove_checkout(self, path: Path, branch: str, registration: Path) -> None:
        if any(
            item != path and item.is_relative_to(path) for item in self._registered()
        ):
            raise WorktreeError("Another worktree is registered inside the worktree.")
        unfinished = not _present(registration / "grithstow-ready")
        initial: dict[str, int] | None = {} if unfinished else None
        folders = check_tree(path, initial)
        if unfinished:
            self._check_unfinished(registration, branch, path, inventory=initial)
        else:
            self._branch(path, branch)
            self._require_clean(path)
        checking = path.with_name(f".checking-{path.name}")
        aside = path.with_name(f".removing-{path.name}-{uuid4().hex}")
        journal = registration / "grithstow-probe-readonly"
        deadline = time.monotonic() + 3
        while True:
            move_aside(path, checking, folders, deadline)
            try:
                inventory: dict[str, int] = {}
                check_tree(checking, inventory, original=path)
                probe_files(checking, inventory, journal)
                final_entries: dict[str, int] = {}
                check_tree(checking, final_entries, original=path)
                if inventory != final_entries:
                    raise WorktreeError(
                        "The worktree changed during the removal check."
                    )
                if unfinished:
                    self._registration(path, branch)
                    self._check_unfinished(
                        registration, branch, checking, inventory=final_entries
                    )
                else:
                    self._require_clean(checking, registration)
                (registration / aside.name).write_text(json.dumps(inventory), "ascii")
                os.rename(checking, aside)
                break
            except OSError as exc:
                (registration / aside.name).unlink(missing_ok=True)
                restore_tree(checking, path, journal)
                if time.monotonic() >= deadline:
                    raise WorktreeError(
                        "The worktree remains whole at its assigned path and registered."
                    ) from exc
                time.sleep(0.1)
            except BaseException:
                restore_tree(checking, path, journal)
                raise
        self._complete_removal(path, aside, registration, inventory)

    def _require_clean(self, path: Path, registration: Path | None = None) -> None:
        options: list[str] = ["-c", "core.longpaths=true"] if os.name == "nt" else []
        if registration is not None:
            options += [
                f"--git-dir={registration}",
                f"--work-tree={path}",
                "-c",
                "core.untrackedCache=false",
                "-c",
                "core.fsmonitor=false",
            ]
        entries = self._lines(path, *options, "ls-files", "-v", "-z")
        if any(entry[0] == "S" or entry[0].islower() for entry in entries):
            raise WorktreeError("Some tracked files are hidden from Git status.")
        if self._git_output(
            path,
            *options,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ):
            raise WorktreeError("The worktree contains uncommitted changes.")

    def commit(self, wt: Worktree, message: str, paths: tuple[str, ...]) -> str:
        try:
            path = self._validate(wt)
            return self._commit(path, wt.touches, message, paths)
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, WorktreeError):
                raise
            raise WorktreeError(
                "Could not commit the selected worktree paths."
            ) from exc

    def _commit(
        self, path: Path, touches: tuple[str, ...], message: str, paths: tuple[str, ...]
    ) -> str:
        requested = tuple(_relative(name) for name in paths)
        allowed = tuple(_relative(name) for name in touches)
        if not requested or any(
            _protected(name)
            or not any(
                _covers(name + "/child" if folder else name, scope)
                for scope in allowed
                if not folder or scope[1]
            )
            for name, folder in requested
        ):
            raise WorktreeError("Requested paths must be inside the story's touches.")
        for state in (
            "MERGE_HEAD",
            "CHERRY_PICK_HEAD",
            "REVERT_HEAD",
            "rebase-apply",
            "rebase-merge",
        ):
            if _present(self._git_path(path, state)):
                raise WorktreeError(
                    "Another Git operation is in progress in the worktree."
                )
        index = self._git_path(path, "index")
        lock = index.with_name("index.lock")
        with lock.open("xb"):
            pass
        try:
            with tempfile.TemporaryDirectory(dir=index.parent) as temporary:
                alternate = Path(temporary) / "index"
                shutil.copyfile(index, alternate)
                diff = ("diff", "--cached", "--name-only", "--no-renames", "-z", "--")
                staged = self._lines(path, *diff, index=alternate)
                candidates = self._lines(
                    path,
                    "ls-files",
                    "-z",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                    index=alternate,
                )
                permitted = {
                    name
                    for name in (*candidates, *staged)
                    if not _protected(name)
                    and any(_covers(name, scope) for scope in requested)
                }
                if any(name not in permitted for name in staged):
                    raise WorktreeError("Other changes are already staged.")
                selected = sorted(permitted.intersection(candidates))
                for name in selected:
                    _relative(name)
                    target = path / name
                    parent = target.parent
                    if (
                        parent.resolve() != parent
                        or target.is_junction()
                        or (target.is_dir() and not target.is_symlink())
                    ):
                        raise WorktreeError(
                            "A selected path is a directory or passes through a redirected directory."
                        )
                if selected:
                    self._git_output(
                        path,
                        "--literal-pathspecs",
                        "add",
                        "--pathspec-from-file=-",
                        "--pathspec-file-nul",
                        "--",
                        index=alternate,
                        input_data=b"".join(
                            os.fsencode(name) + b"\0" for name in selected
                        ),
                    )
                changed = self._lines(path, *diff, index=alternate)
                if not changed or any(name not in permitted for name in changed):
                    raise WorktreeError("There are no eligible changes to commit.")
                before = self._revision(path, "HEAD")
                self._git_output(
                    path,
                    "commit",
                    "--no-gpg-sign",
                    "--cleanup=verbatim",
                    "-m",
                    message,
                    index=alternate,
                )
                after = self._revision(path, "HEAD")
                committed = self._lines(
                    path,
                    "diff",
                    "--name-only",
                    "--no-renames",
                    "-z",
                    before,
                    after,
                    "--",
                )
                if any(name not in permitted for name in committed):
                    self._git_output(path, "update-ref", "HEAD", before, after)
                    raise WorktreeError(
                        "A commit hook staged a path outside the selected changes."
                    )
                alternate.replace(index)
                return after
        finally:
            lock.unlink()

    def push(self, wt: Worktree) -> None:
        try:
            path = self._validate(wt)
            if (
                self._ready_file(path).read_text(encoding="ascii").strip()
                != wt.base_sha
            ):
                raise WorktreeError(
                    "The worktree base does not match its registered base."
                )
            config = self._git_output(path, "config", "--includes", "--null", "--list")
            keys = {item.partition(b"\n")[0].lower() for item in config.split(b"\0")}
            if any(
                key.startswith(b"url.")
                and key.endswith((b".insteadof", b".pushinsteadof"))
                for key in keys
            ):
                raise WorktreeError("Git URL rewrites are not allowed when pushing.")
            urls = self._git_output(
                path, "remote", "get-url", "--push", "--all", "origin"
            ).splitlines()
            if len(urls) != 1 or not self._allowed_remote(decode(urls[0])):
                raise WorktreeError(
                    "Origin must point to this project's permitted push destination."
                )
            if keys & {b"remote.origin.vcs", b"remote.origin.receivepack"}:
                raise WorktreeError(
                    "External remote helpers are not allowed for origin."
                )
            ref = f"refs/heads/{wt.branch}"
            self._git_output(
                path,
                "-c",
                "remote.origin.mirror=false",
                "-c",
                "push.followTags=false",
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.file.allow=always",
                "-c",
                "protocol.https.allow=always",
                "-c",
                "protocol.ssh.allow=always",
                "push",
                "--",
                "origin",
                f"{ref}:{ref}",
            )
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, WorktreeError):
                raise
            raise WorktreeError("Could not push the story branch.") from exc

    def _allowed_remote(self, url: str) -> bool:
        local = Path(url)
        if local.is_absolute() and not url.startswith(("//", "\\\\")):
            resolved = local.resolve()
            return not str(resolved).startswith(("//", "\\\\")) and all(
                part.casefold().removesuffix(".git") != "modelforge"
                for part in resolved.parts
            )
        expected = PROJECT_REMOTES.get(self.project)
        return expected is not None and _github_repo(url) == expected
