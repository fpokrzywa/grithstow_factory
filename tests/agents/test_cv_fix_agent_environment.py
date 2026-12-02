"""CV-fix B: child_environment and resolve_program refusals and PATH lookup.

Nothing here starts a program. Launchers are small files in a scratch folder.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from grithstow.agents.environment import child_environment, resolve_program
from grithstow.agents.model import AgentError

NAME = "cvfixtool.cmd" if os.name == "nt" else "cvfixtool"


def make_launcher(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    launcher = folder / NAME
    launcher.write_bytes(b"#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    return launcher


def test_child_environment_refuses_a_redirected_temp_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()

    def redirected(self: Path) -> bool:
        return True

    monkeypatch.setattr(Path, "is_junction", redirected)

    with pytest.raises(AgentError, match="temporary directory is redirected"):
        child_environment({"PATH": "x"}, worktree)


def test_child_environment_keeps_only_allowed_names(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()

    env = child_environment({"path": "p", "SECRET_THING": "s"}, worktree)

    assert env["PATH"] == "p"
    assert "SECRET_THING" not in env
    assert env["TMPDIR"] == str(worktree / ".tmp")
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_a_bare_name_is_found_on_the_given_search_path(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()
    launcher = make_launcher(tmp_path.resolve() / "tools")

    found = resolve_program(NAME, worktree, {"PATH": str(launcher.parent)})

    assert found == launcher.resolve()


def test_an_absolute_launcher_is_accepted_outside_the_worktree(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()
    launcher = make_launcher(tmp_path.resolve() / "tools")

    assert resolve_program(launcher, worktree, {}) == launcher.resolve()


def test_a_search_path_entry_inside_the_worktree_is_passed_over(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    inside = make_launcher(worktree / "bin")
    outside = make_launcher(tmp_path.resolve() / "tools")
    search = os.pathsep.join([str(inside.parent), str(outside.parent)])

    found = resolve_program(NAME, worktree, {"PATH": search})

    assert found == outside.resolve()


def test_a_launcher_only_inside_the_worktree_is_refused(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    inside = make_launcher(worktree / "bin")

    with pytest.raises(AgentError, match="outside the worktree"):
        resolve_program(NAME, worktree, {"PATH": str(inside.parent)})


def test_a_missing_entry_is_passed_over_and_a_later_one_is_used(
    tmp_path: Path,
) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()
    launcher = make_launcher(tmp_path.resolve() / "tools")
    search = os.pathsep.join([str(tmp_path.resolve() / "absent"), str(launcher.parent)])

    assert resolve_program(NAME, worktree, {"PATH": search}) == launcher.resolve()


def test_a_name_that_is_in_no_search_entry_is_refused(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()
    empty = tmp_path.resolve() / "empty"
    empty.mkdir()

    with pytest.raises(AgentError, match="executable and outside the worktree"):
        resolve_program(NAME, worktree, {"PATH": str(empty)})


def test_relative_search_entries_are_ignored(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()

    with pytest.raises(AgentError, match="executable and outside the worktree"):
        resolve_program(NAME, worktree, {"PATH": "relative-folder"})


def test_a_name_with_a_folder_part_is_refused_without_a_search(tmp_path: Path) -> None:
    worktree = tmp_path.resolve() / "wt"
    worktree.mkdir()
    launcher = make_launcher(tmp_path.resolve() / "tools")

    with pytest.raises(AgentError, match="executable and outside the worktree"):
        resolve_program(
            f"tools/{NAME}", worktree, {"PATH": str(launcher.parent.parent)}
        )
