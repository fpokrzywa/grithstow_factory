"""Fixtures for the S0-4 worktree tests. Helpers live in worktree_support.py.

Nothing here writes outside pytest's tmp_path. Every git call the tests make or trigger
runs with an isolated global and system config, no terminal prompt, and no inherited
GIT_* variables other than the ones set below.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from worktree_support import Checkout, Env, make_checkout


def check_not_in_checkout(path: Path) -> None:
    """Fail clearly when tmp_path sits inside a git checkout (a .git entry on the way up)."""
    for folder in (path, *path.parents):
        if (folder / ".git").exists():
            pytest.fail(
                f"tmp_path {path} is inside the git checkout {folder}; "
                "run the S0-4 tests where the temp folder is outside every checkout",
                pytrace=False,
            )


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Host git settings, credentials and prompts play no part in any test."""
    check_not_in_checkout(tmp_path)
    global_config = tmp_path / "gitconfig-global"
    global_config.write_bytes(b"")
    monkeypatch.delenv("GRITHSTOW_WORK", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", global_config.as_posix())
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return make_checkout(tmp_path)


@pytest.fixture
def env(checkout: Checkout, tmp_path: Path) -> Env:
    return Env(checkout=checkout, work_root=tmp_path / "work")
