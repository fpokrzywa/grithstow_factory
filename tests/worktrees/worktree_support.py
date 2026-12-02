"""Helpers for the S0-4 worktree tests (tests/worktrees/test_worktree_*.py).

Nothing here is a test. Every test builds its own checkout, bare remote and work_root
under pytest's tmp_path, and nothing is written outside it. Every git call runs with
an isolated global config (conftest.py), so host settings play no part.

Assumptions the tests make about the builder (the orchestrator logs these in DECISIONS.md):
A1. grithstow.worktrees exports Worktree (the frozen, keyword-only dataclass of
    docs/contracts/run.md), GitWorktrees, WorktreeError, FactoryConfig and load_config.
A2. GitWorktrees(repo, *, project, work_root, base_ref, python=None, sync=None).
    start(project, story_id, touches) returns a Worktree. Starting a story that already
    has a worktree returns that same worktree and creates nothing new. sync(path) runs
    once per newly created worktree, with that worktree's path.
A3. Every refusal raises WorktreeError with a plain-English message. A refusal creates
    and deletes nothing. A refused push or commit leaves the remote, the index and
    HEAD as they were.
A4. Story ids follow the S0-2 rule (grithstow.tickets.validation): letters and digits,
    dot-separated, then "-" and digits, and not a Windows device name.
A5. GitWorktrees takes temp_roots: Sequence[Path] | None = None. work_root must be
    absolute, not under any temp root, and not inside any git checkout; a relative
    work_root is refused. None means the system temp folders: tempfile.gettempdir()
    and, on Windows, the Windows Temp folder. Tests pass temp_roots=() and a work_root
    under tmp_path, except the temp-folder refusal tests. A missing parent of work_root
    is created.
A6. The factory's base branch is phase/p1 in these fixtures. The real base is per
    project; the tests pass base_ref explicitly.
A7. A story's worktree path is deterministic: the same story always maps to the same
    folder, so a repaired start can be checked against the path that was used before.
A8. Every remote the tests use is a bare repository on a local path, except the
    refused-remote test, which points origin at https://git.invalid/other/project.git
    (the .invalid name never resolves). A broken implementation cannot reach a host.
A9. Forced pushes and bypassed hooks are checked by behaviour, not by recording git
    argv: a non-fast-forward push must fail with the remote unchanged, and a
    pre-push hook that always refuses must run (so --no-verify was not used).
A10. On Windows, a link that points outside the worktree is a directory junction made
    with `cmd /c mklink /J` (no privilege needed). On POSIX it is a symlink. A held
    file is an open handle on Windows; on POSIX the holding folder is made read-only
    (this does not block deletion when the tests run as root).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from grithstow.worktrees import GitWorktrees, Worktree

PROJECT = "linnake"
BASE_REF = "phase/p1"
STORY = "S0-4"
TOUCHES: tuple[str, ...] = ("src/app/", "docs/notes.md")
REPO_AUTHOR_NAME = "Repo Author"
REPO_AUTHOR_EMAIL = "repo.author@example.invalid"


GIT_ISOLATION: frozenset[str] = frozenset(
    {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT"}
)


def scrubbed_env() -> dict[str, str]:
    """The environment for git: no inherited repository pointers or config, no API keys.

    Only the isolation variables set by conftest.py survive from the GIT_* family.
    """
    return {
        key: value
        for key, value in os.environ.items()
        if (not key.startswith("GIT_") or key in GIT_ISOLATION)
        and not key.endswith("_API_KEY")
    }


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-c",
            "user.name=s0-4 fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=scrubbed_env(),
        timeout=120,
        check=False,
    )


def git(cwd: Path, *args: str) -> str:
    """Run git and return its stdout without the surrounding whitespace."""
    return git_raw(cwd, *args).strip()


def git_raw(cwd: Path, *args: str) -> str:
    """Run git and return its stdout exactly (status output needs its leading spaces)."""
    proc = _git(cwd, *args)
    if proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}"
        )
    return proc.stdout


def git_code(cwd: Path, *args: str) -> int:
    return _git(cwd, *args).returncode


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


@dataclass(frozen=True, slots=True)
class Checkout:
    repo: Path
    remote: Path  # a bare repository, empty at the start of each test
    base_sha: str  # head of BASE_REF


def make_checkout(root: Path) -> Checkout:
    """A main checkout with one base commit on main and on BASE_REF, and a bare remote."""
    git(root, "init", "-q", "--bare", "remote.git")
    remote = root / "remote.git"
    repo = root / "checkout"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "config", "user.name", REPO_AUTHOR_NAME)
    git(repo, "config", "user.email", REPO_AUTHOR_EMAIL)
    write(repo / "README.md", "base\n")
    write(repo / ".gitignore", ".venv/\n.tmp/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "branch", BASE_REF)
    git(repo, "remote", "add", "origin", remote.as_posix())
    return Checkout(repo=repo, remote=remote, base_sha=git(repo, "rev-parse", BASE_REF))


@dataclass
class SyncSpy:
    """Stands in for `uv sync --frozen --offline`: records each path it is given."""

    calls: list[Path] = field(default_factory=list[Path])

    def __call__(self, path: Path) -> None:
        self.calls.append(path)


@dataclass
class Env:
    checkout: Checkout
    work_root: Path
    sync: SyncSpy = field(default_factory=SyncSpy)

    @property
    def repo(self) -> Path:
        return self.checkout.repo

    @property
    def remote(self) -> Path:
        return self.checkout.remote

    def gw(
        self,
        work_root: Path | None = None,
        *,
        temp_roots: Sequence[Path] | None = (),
    ) -> GitWorktrees:
        """A GitWorktrees for this checkout. temp_roots=() by default; None means the system temp folders."""
        return GitWorktrees(
            self.repo,
            project=PROJECT,
            work_root=self.work_root if work_root is None else work_root,
            base_ref=BASE_REF,
            sync=self.sync,
            temp_roots=temp_roots,
        )

    def start(self, story: str = STORY) -> Worktree:
        return self.gw().start(PROJECT, story, TOUCHES)


def registrations(repo: Path) -> list[Path]:
    """Every folder git lists as a worktree of repo, the main checkout included."""
    out = git(repo, "worktree", "list", "--porcelain")
    return [
        Path(line[len("worktree ") :]).resolve()
        for line in out.splitlines()
        if line.startswith("worktree ")
    ]


def registered(repo: Path) -> set[Path]:
    return set(registrations(repo))


def branch_exists(repo: Path, branch: str) -> bool:
    return (
        git_code(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}") == 0
    )


def ref_sha(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", ref)


def current_branch(path: Path) -> str:
    return git(path, "rev-parse", "--abbrev-ref", "HEAD")


def head_sha(path: Path) -> str:
    return git(path, "rev-parse", "HEAD")


def status_entries(path: Path) -> dict[str, str]:
    """`git status --porcelain` as {path: two-letter status}, untracked files listed one by one."""
    entries: dict[str, str] = {}
    for line in git_raw(
        path, "status", "--porcelain=v1", "--untracked-files=all"
    ).splitlines():
        entries[line[3:]] = line[:2]
    return entries


def porcelain_free(path: Path) -> bool:
    """True when git reports no changes at all in path (no tracked edits, no untracked files)."""
    return status_entries(path) == {}


def staged_paths(path: Path) -> str:
    return git(path, "diff", "--cached", "--name-only")


def remote_refs(remote: Path) -> dict[str, str]:
    refs: dict[str, str] = {}
    for line in git(
        remote, "for-each-ref", "--format=%(refname) %(objectname)"
    ).splitlines():
        name, _, sha = line.partition(" ")
        refs[name] = sha
    return refs


def commit_file(path: Path, rel: str, text: str, message: str = "S0-4 change") -> str:
    """Write a file in a worktree, commit it, and return the new head."""
    write(path / rel, text)
    git(path, "add", "--", rel)
    git(path, "commit", "-q", "-m", message)
    return head_sha(path)


def changed_files(path: Path, sha: str) -> list[str]:
    return sorted(git(path, "show", "--name-only", "--format=", sha).splitlines())


class HeldFile:
    """Keeps one file in `folder` from being deleted until release().

    Windows: the file stays open without FILE_SHARE_DELETE. POSIX: the folder is made
    read-only, so its entries cannot be unlinked. The POSIX lock does not hold when the
    tests run as root.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._file = write(folder / "held.bin", "held\n")
        self._handle: BinaryIO | None = None

    def hold(self) -> None:
        if os.name == "nt":
            self._handle = self._file.open("rb")
        else:
            os.chmod(self._folder, 0o500)

    def release(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None
        if os.name != "nt" and self._folder.exists():  # finish may have removed it
            os.chmod(self._folder, 0o700)


def link_out(link: Path, target: Path) -> None:
    """A link at `link` that points at the folder `target`: a junction on Windows, a symlink elsewhere."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
            timeout=60,
        )
    else:
        os.symlink(target, link, target_is_directory=True)
