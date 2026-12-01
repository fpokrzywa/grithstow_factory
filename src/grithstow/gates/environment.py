"""How the gates start programs: what they may see and where they are found.

Every child process gets an environment built from the two allow-lists below; nothing
else crosses over from the host, so a token, an agent socket or a variable that steers
a tool (`PYTEST_ADDOPTS`, `GIT_DIR`, `NODE_OPTIONS`, ...) never arrives. Programs are
looked up on a PATH without relative entries and without folders of the checkout, and
they start in a folder that is not the checkout. tools/gates/run_all.sh applies the same
rules (and the same names) to the process these gates run in.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from grithstow.gates.models import GateError

# Needed to start a program at all. No entry holds a credential.
SYSTEM_VARIABLES: frozenset[str] = frozenset(
    {
        # programs: git, bash, node
        "PATH",
        # Windows: the loader, sockets and crypto do not start without these
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        # Windows: run .cmd launchers
        "COMSPEC",
        "PATHEXT",
        # Windows: installed programs find their own files
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "PROGRAMDATA",
        # Windows: platform and worker-count detection
        "OS",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        # scratch files
        "TEMP",
        "TMP",
        "TMPDIR",
        # text encoding and time zone
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
    }
)

# Where the user's profile is. Given to programs that do not run code of the checkout:
# pyright keeps its downloaded program there, and git reads safe.directory there. Tests
# get an empty throwaway profile instead.
PROFILE_VARIABLES: frozenset[str] = frozenset(
    {
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
    }
)

# Set for every child. PYTHONSAFEPATH keeps the working folder off sys.path, so a
# module next to the code can never be imported as a tool.
FIXED_VARIABLES: Mapping[str, str] = {
    "PYTHONSAFEPATH": "1",
    "PYTHONNOUSERSITE": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYRIGHT_PYTHON_IGNORE_WARNINGS": "1",
    "NoDefaultCurrentDirectoryInExePath": "1",
}


@dataclass(frozen=True, slots=True)
class ToolRun:
    returncode: int
    stdout: str
    stderr: str


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float = 600,
) -> ToolRun | None:
    """Run a command; None when it cannot start or times out."""
    try:
        proc = subprocess.run(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return ToolRun(proc.returncode, proc.stdout, proc.stderr)


def is_inside(path: Path, folder: Path) -> bool:
    """True when `path` is `folder` or below it, as spelled or with links resolved."""
    try:
        outer = {
            os.path.normcase(os.path.abspath(folder)),
            os.path.normcase(os.path.realpath(folder)),
        }
        inner = {
            os.path.normcase(os.path.abspath(path)),
            os.path.normcase(os.path.realpath(path)),
        }
    except (OSError, ValueError):
        return True  # cannot tell, so treat it as inside
    return any(
        item == base or item.startswith(base.rstrip("\\/") + os.sep)
        for item in inner
        for base in outer
    )


def is_real_venv(venv: Path, factory_root: Path) -> bool:
    """True for a real folder at exactly <factory>/.venv.

    Not a symbolic link and not a junction, and its resolved path is itself, so the
    folder cannot be another one of the checkout (or of anywhere) under that name.
    """
    try:
        if not venv.is_dir() or os.path.islink(venv) or os.path.isjunction(venv):
            return False
        own = os.path.join(os.path.realpath(factory_root), ".venv")
        return os.path.normcase(os.path.realpath(venv)) == os.path.normcase(own)
    except (OSError, ValueError):
        return False


def safe_search_path(raw: str, blocked: Iterable[Path]) -> list[str]:
    """PATH entries that are absolute and outside every blocked folder."""
    folders = list(blocked)
    kept: list[str] = []
    for item in raw.split(os.pathsep):
        entry = item.strip().strip('"')
        if not entry or not Path(entry).is_absolute():
            continue
        if any(is_inside(Path(entry), folder) for folder in folders):
            continue
        kept.append(entry)
    return kept


class Host:
    """Allow-listed environments and program lookup for one run over one checkout."""

    def __init__(self, worktree: Path, work: Path, factory_root: Path) -> None:
        self.worktree = worktree
        self.work = work
        self.factory_root = factory_root
        self.neutral = work / "cwd"
        self.neutral.mkdir(parents=True, exist_ok=True)
        self._search = safe_search_path(os.environ.get("PATH", ""), [worktree])

    def environment(
        self, extra: Mapping[str, str] | None = None, *, profile: bool = True
    ) -> dict[str, str]:
        names = SYSTEM_VARIABLES | PROFILE_VARIABLES if profile else SYSTEM_VARIABLES
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() in names and key.upper() != "PATH"
        }
        env["PATH"] = os.pathsep.join(self._search)
        env.update(FIXED_VARIABLES)
        env.update(extra or {})
        return env

    def sealed_environment(
        self, extra: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        """For code that agents wrote: throwaway profile, temp folder and git config."""
        home = self.work / "home"
        temp = self.work / "tmp"
        github = self.work / "gh"
        for folder in (home, temp, github):
            folder.mkdir(parents=True, exist_ok=True)
        env = self.environment(profile=False)
        for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
            env[name] = str(home)
        for name in ("TEMP", "TMP", "TMPDIR"):
            env[name] = str(temp)
        env["GH_CONFIG_DIR"] = str(github)
        env.update(self.isolated_git())
        env.update(extra or {})
        return env

    def isolated_git(self) -> dict[str, str]:
        """git without system or user config: no credential helper, filter or hook."""
        config = self.work / "empty.gitconfig"
        config.touch()
        return {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
        }

    def find(self, name: str) -> str | None:
        """A program on the safe PATH, or an explicit absolute path; None if there is none.

        Nothing inside the checkout is ever found, whichever way it is spelled or linked.
        """
        if os.path.dirname(name):
            path = Path(name)
            usable = path.is_absolute() and path.is_file()
            if not usable or is_inside(path, self.worktree):
                return None
            return str(path)
        suffixes = [""]
        if os.name == "nt":
            listed = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
            suffixes = [item for item in listed if item]
            if Path(name).suffix:
                suffixes.insert(0, "")
        for folder in self._search:
            for suffix in suffixes:
                candidate = Path(folder) / f"{name}{suffix}"
                if (
                    candidate.is_file()
                    and os.access(candidate, os.X_OK)
                    and not is_inside(candidate, self.worktree)
                ):
                    return str(candidate)
        return None

    def _own_environment(self, name: str) -> str | None:
        """The running factory's own `.venv`, when the factory is the tree under test.

        Then the gates themselves come from that tree, so its environment adds nothing
        to what is trusted. run_all.sh has the same single exception.
        """
        try:
            own = os.path.samefile(self.worktree, self.factory_root)
        except OSError:
            own = False
        path = Path(name)
        usable = own and path.is_absolute() and path.is_file()
        venv = self.factory_root / ".venv"
        if not usable or not is_real_venv(venv, self.factory_root):
            return None
        if not is_inside(path.parent, venv):
            return None
        # Where its links end: outside the checkout, or a file of .venv that no other
        # name links to (the other name may be a tracked program).
        try:
            real = Path(os.path.realpath(path))
            if is_inside(real, self.worktree) and not (
                is_inside(real, venv) and real.stat().st_nlink == 1
            ):
                return None
        except OSError:
            return None
        return str(path)

    def python(self) -> str:
        """The interpreter for the tools: GRITHSTOW_PYTHON, else the running one."""
        wanted = os.environ.get("GRITHSTOW_PYTHON") or sys.executable
        found = self.find(wanted) or self._own_environment(wanted)
        if found is None:
            raise GateError("no usable python outside the checkout: tool missing")
        return found


def remove_tree(path: Path) -> None:
    """Delete a scratch folder; git objects are read-only, which Windows refuses."""

    def retry(
        _function: Callable[..., object], name: str, _error: BaseException
    ) -> None:
        try:
            link = os.path.islink(name)
            if not link:
                os.chmod(name, stat.S_IRWXU)
            if os.path.isdir(name) and not link:
                os.rmdir(name)
            else:
                os.unlink(name)
        except OSError:
            return

    shutil.rmtree(path, onexc=retry)
