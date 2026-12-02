"""LV-fix acceptance AC8: tool caches of an agent process are turned off.

The child of both runners gets RUFF_NO_CACHE, PYTHONDONTWRITEBYTECODE, a null MYPY cache,
no pytest cache provider and a coverage file at `<worktree>/.coverage` (an exempt name).
PYTHONPYCACHEPREFIX and RUFF_CACHE_DIR are not set, a parent environment cannot override
any of this, and no new folder appears under the state folder.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast

import pytest
from agent_support import Harness, base_env, result_step, write_step
from codex_support import PROFILE_IDS, PROFILES, STORY6, Profile, execute

from grithstow.agents import RunStatus


def child_env(h: Harness) -> dict[str, str]:
    calls = h.calls()
    assert len(calls) == 1, f"expected one child call, saw {len(calls)}"
    return cast(dict[str, str], calls[0]["env"])


def assert_off(env: dict[str, str], worktree: Path) -> None:
    assert env.get("RUFF_NO_CACHE") == "true"
    assert env.get("PYTHONDONTWRITEBYTECODE") == "1"
    assert env.get("MYPY_CACHE_DIR") == os.devnull
    assert "-p no:cacheprovider" in env.get("PYTEST_ADDOPTS", "")
    assert env.get("COVERAGE_FILE") == str(worktree / ".coverage")
    assert "PYTHONPYCACHEPREFIX" not in env
    assert "RUFF_CACHE_DIR" not in env


def state_folders(state: Path) -> set[str]:
    return {p.relative_to(state).as_posix() for p in state.rglob("*") if p.is_dir()}


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac8_tool_caches_are_turned_off(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [write_step("src/app/feature.py", "x = 1\n"), result_step("ok")],
    )

    assert result.status is RunStatus.OK, result.violations
    assert_off(child_env(harness), wt.path)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac8_a_parent_environment_cannot_turn_a_cache_back_on(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)
    inside = str(wt.path / ".cache-inside")
    parent = base_env(
        {
            "RUFF_CACHE_DIR": inside,
            "RUFF_NO_CACHE": "false",
            "MYPY_CACHE_DIR": inside,
            "COVERAGE_FILE": inside,
            "PYTHONPYCACHEPREFIX": inside,
            "PYTHONDONTWRITEBYTECODE": "",
            "PYTEST_ADDOPTS": "-x",
        }
    )

    execute(harness, profile, [result_step("ok")], env=parent)

    assert_off(child_env(harness), wt.path)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac8_no_cache_folder_is_made_in_the_state_folder(
    harness: Harness, profile: Profile
) -> None:
    execute(harness, profile, [result_step("ok")])

    folders = state_folders(harness.state_dir)
    assert not [name for name in folders if name.endswith(".tool-cache")], folders
    assert not [name for name in folders if "cache" in name.lower()], folders
