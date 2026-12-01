import os
import shutil
from collections.abc import Mapping
from pathlib import Path

from .model import AgentError

_ALLOWED = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "LANG",
        "LC_ALL",
    }
)


def child_environment(parent: Mapping[str, str], worktree: Path) -> dict[str, str]:
    if any(key.upper().endswith("_API_KEY") for key in parent):
        raise AgentError("An API key is set in the parent environment.")
    temp = worktree / ".tmp"
    if temp.resolve() != temp or temp.is_junction():
        raise AgentError("The worktree temporary directory is redirected.")
    env = {key.upper(): parent[key] for key in parent if key.upper() in _ALLOWED}
    env.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp), GIT_TERMINAL_PROMPT="0")
    return env


def resolve_program(name: str | Path, worktree: Path, env: Mapping[str, str]) -> Path:
    requested = Path(name)
    if requested.is_absolute():
        candidates = (requested,)
    elif requested.name == str(name):
        candidates = tuple(
            path / requested
            for entry in os.get_exec_path(env)
            if (path := Path(entry.strip('"'))).is_absolute()
        )
    else:
        candidates = ()
    for candidate in candidates:
        if candidate.resolve().is_relative_to(worktree):
            continue
        found = shutil.which(str(candidate))
        if found:
            target = Path(found).resolve(strict=True)
            if not target.is_relative_to(worktree) and not str(target).startswith(
                ("//", "\\\\")
            ):
                if (
                    os.name == "nt"
                    and target.suffix.lower() in {".cmd", ".bat"}
                    and any(char in str(target) for char in '%!^&|<>()"\r\n')
                ):
                    raise AgentError("Unsafe launcher path for a Windows batch file.")
                return target
    raise AgentError("The agent launcher must be executable and outside the worktree.")
