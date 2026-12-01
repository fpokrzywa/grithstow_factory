"""Fixtures for the S0-5 Claude adapter tests. Helpers live in agent_support.py.

Nothing here writes outside pytest's tmp_path. Every git call runs with an isolated
global and system config, no terminal prompt, and no inherited GIT_* variables. The
home folder points into tmp_path too, so no test reads or writes a real profile.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from agent_support import Harness, make_harness


def check_not_in_checkout(path: Path) -> None:
    """Fail clearly when tmp_path sits inside a git checkout (a .git entry on the way up)."""
    for folder in (path, *path.parents):
        if (folder / ".git").exists():
            pytest.fail(
                f"tmp_path {path} is inside the git checkout {folder}; "
                "run the S0-5 tests where the temp folder is outside every checkout",
                pytrace=False,
            )


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    check_not_in_checkout(tmp_path)
    global_config = tmp_path / "gitconfig-global"
    global_config.write_bytes(b"")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("GRITHSTOW_WORK", raising=False)
    monkeypatch.setenv("HOME", home.as_posix())
    monkeypatch.setenv("USERPROFILE", home.as_posix())
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", global_config.as_posix())
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return make_harness(tmp_path)
