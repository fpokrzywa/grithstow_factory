"""CV-fix A: how the gates start programs, and where they may find them.

Covers run_command (a program that cannot start or runs too long), the path helpers
(is_inside, is_real_venv, safe_search_path), program lookup on a safe PATH, the choice
of the interpreter for the tools, and the scratch-folder removal that must not fail.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from grithstow.gates.environment import (
    Host,
    ToolRun,
    is_inside,
    is_real_venv,
    remove_tree,
    run_command,
    safe_search_path,
)
from grithstow.gates.models import GateError

NUL = "\0"


def make_program(folder: Path, name: str) -> Path:
    """A file that counts as a program on this platform (.cmd on Windows)."""
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path = folder / f"{name}.cmd"
        path.write_bytes(b"@echo off\r\n")
        return path
    path = folder / name
    path.write_bytes(b"#!/bin/sh\n")
    path.chmod(0o755)
    return path


def host(tmp_path: Path, factory: Path | None = None) -> Host:
    worktree = tmp_path / "worktree"
    worktree.mkdir(exist_ok=True)
    return Host(worktree, tmp_path / "work", factory or tmp_path / "factory")


# run_command ---------------------------------------------------------------------------


def test_run_command_returns_the_exit_code_and_both_streams(tmp_path: Path) -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"

    run = run_command([sys.executable, "-c", code], cwd=tmp_path, env=os.environ)

    assert run == ToolRun(3, "out\n", "err\n")


def test_run_command_is_none_when_the_program_cannot_start(tmp_path: Path) -> None:
    run = run_command([str(tmp_path / "no-such-program")], cwd=tmp_path, env={})

    assert run is None


def test_run_command_is_none_when_the_working_folder_is_missing(
    tmp_path: Path,
) -> None:
    run = run_command([sys.executable, "-c", "pass"], cwd=tmp_path / "gone", env={})

    assert run is None


def test_run_command_is_none_when_the_program_runs_too_long(tmp_path: Path) -> None:
    code = "import time; time.sleep(30)"

    run = run_command(
        [sys.executable, "-c", code], cwd=tmp_path, env=os.environ, timeout=0.5
    )

    assert run is None


# is_inside, is_real_venv, safe_search_path ---------------------------------------------


def test_a_path_is_inside_its_folder_and_the_folder_itself(tmp_path: Path) -> None:
    assert is_inside(tmp_path / "a" / "b", tmp_path)
    assert is_inside(tmp_path, tmp_path)


def test_a_sibling_whose_name_starts_the_same_is_not_inside(tmp_path: Path) -> None:
    assert not is_inside(tmp_path / "folder-two" / "x", tmp_path / "folder")


def test_a_real_venv_folder_of_the_factory_is_real(tmp_path: Path) -> None:
    venv = tmp_path / ".venv"
    venv.mkdir()

    assert is_real_venv(venv, tmp_path)


def test_a_missing_venv_is_not_real(tmp_path: Path) -> None:
    assert not is_real_venv(tmp_path / ".venv", tmp_path)


def test_a_venv_of_another_folder_is_not_real(tmp_path: Path) -> None:
    other = tmp_path / "other" / ".venv"
    other.mkdir(parents=True)

    assert not is_real_venv(other, tmp_path)


def test_a_venv_whose_factory_path_cannot_be_resolved_is_not_real(
    tmp_path: Path,
) -> None:
    venv = tmp_path / ".venv"
    venv.mkdir()

    assert not is_real_venv(venv, Path(f"{tmp_path}{NUL}x"))


def test_safe_search_path_keeps_only_absolute_entries_outside_blocked_folders(
    tmp_path: Path,
) -> None:
    blocked = tmp_path / "checkout"
    good = tmp_path / "good"
    quoted = tmp_path / "quoted"
    raw = os.pathsep.join(
        [
            "",
            "   ",
            "relative" + os.sep + "bin",
            str(blocked / "bin"),
            str(blocked),
            str(good),
            f'"{quoted}"',
        ]
    )

    assert safe_search_path(raw, [blocked]) == [str(good), str(quoted)]


def test_safe_search_path_without_blocked_folders_keeps_every_absolute_entry(
    tmp_path: Path,
) -> None:
    raw = os.pathsep.join([str(tmp_path / "a"), "rel", str(tmp_path / "b")])

    assert safe_search_path(raw, []) == [str(tmp_path / "a"), str(tmp_path / "b")]


# Host.find -----------------------------------------------------------------------------


def test_find_returns_a_program_on_the_safe_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = make_program(tmp_path / "bin", "gate-tool")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    found = host(tmp_path).find("gate-tool")

    assert found is not None
    assert os.path.samefile(found, program)


def test_find_is_none_for_a_program_that_is_on_no_folder_of_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_program(tmp_path / "bin", "gate-tool")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    assert host(tmp_path).find("another-tool") is None


def test_find_never_returns_a_program_inside_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_program(tmp_path / "worktree" / "bin", "gate-tool")
    monkeypatch.setenv("PATH", str(tmp_path / "worktree" / "bin"))

    assert host(tmp_path).find("gate-tool") is None


def test_find_gives_an_explicit_absolute_path_outside_the_checkout(
    tmp_path: Path,
) -> None:
    program = make_program(tmp_path / "elsewhere", "gate-tool")

    assert host(tmp_path).find(str(program)) == str(program)


def test_find_refuses_an_explicit_path_that_is_no_file(tmp_path: Path) -> None:
    assert host(tmp_path).find(str(tmp_path / "elsewhere" / "missing")) is None


def test_find_refuses_an_explicit_path_inside_the_checkout(tmp_path: Path) -> None:
    program = make_program(tmp_path / "worktree" / "bin", "gate-tool")

    assert host(tmp_path).find(str(program)) is None


def test_find_refuses_a_relative_path(tmp_path: Path) -> None:
    assert host(tmp_path).find(os.path.join("bin", "gate-tool")) is None


# Host.python ---------------------------------------------------------------------------


def test_python_is_the_one_named_by_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = make_program(tmp_path / "elsewhere", "my-python")
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(program))

    assert host(tmp_path).python() == str(program)


def test_python_that_does_not_exist_is_a_missing_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(tmp_path / "elsewhere" / "none"))

    with pytest.raises(GateError, match="tool missing"):
        host(tmp_path).python()


def test_python_of_the_factorys_own_venv_is_allowed_when_it_is_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = tmp_path / "factory"
    program = make_program(factory / ".venv" / "bin", "python")
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(program))

    assert Host(factory, tmp_path / "work", factory).python() == str(program)


def test_python_inside_the_factory_but_outside_its_venv_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = tmp_path / "factory"
    (factory / ".venv").mkdir(parents=True)
    program = make_program(factory / "tools", "python")
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(program))

    with pytest.raises(GateError, match="no usable python outside the checkout"):
        Host(factory, tmp_path / "work", factory).python()


def test_python_inside_the_tree_is_refused_when_the_factory_folder_is_not_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "worktree"
    program = make_program(worktree / ".venv" / "bin", "python")
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(program))

    with pytest.raises(GateError, match="no usable python outside the checkout"):
        Host(worktree, tmp_path / "work", tmp_path / "no-factory").python()


def test_python_inside_the_factory_without_a_real_venv_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = tmp_path / "factory"
    program = make_program(factory / "bin", "python")
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(program))

    with pytest.raises(GateError, match="no usable python outside the checkout"):
        Host(factory, tmp_path / "work", factory).python()


# remove_tree ---------------------------------------------------------------------------


def test_remove_tree_deletes_a_folder_with_a_read_only_file(tmp_path: Path) -> None:
    target = tmp_path / "scratch"
    (target / "objects").mkdir(parents=True)
    locked = target / "objects" / "pack"
    locked.write_bytes(b"data")
    locked.chmod(stat.S_IREAD)

    remove_tree(target)

    assert not target.exists()


def test_remove_tree_deletes_an_ordinary_folder(tmp_path: Path) -> None:
    target = tmp_path / "scratch"
    (target / "a" / "b").mkdir(parents=True)
    (target / "a" / "b" / "file").write_bytes(b"x")

    remove_tree(target)

    assert not target.exists()


def test_remove_tree_does_not_fail_for_a_folder_that_is_not_there(
    tmp_path: Path,
) -> None:
    remove_tree(tmp_path / "never-made")

    assert not (tmp_path / "never-made").exists()


def refuse_unlink(patch: pytest.MonkeyPatch, *, times: int) -> list[str]:
    """Make the first `times` deletions of a file named "file" fail; list every attempt."""
    real = os.unlink
    attempts: list[str] = []

    def unlink(path: str, *args: int, **kwargs: int) -> None:
        if os.path.basename(path) == "file":
            attempts.append(path)
            if len(attempts) <= times:
                raise PermissionError(13, "refused", path)
        real(path, *args, **kwargs)

    patch.setattr(os, "unlink", unlink)
    return attempts


def test_remove_tree_retries_a_refused_deletion_and_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "scratch"
    (target / "deeper").mkdir(parents=True)
    (target / "deeper" / "file").write_bytes(b"x")
    attempts = refuse_unlink(monkeypatch, times=1)

    remove_tree(target)

    assert len(attempts) == 2
    assert not target.exists()


def test_remove_tree_gives_up_quietly_when_the_retry_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "scratch"
    (target / "deeper").mkdir(parents=True)
    kept = target / "deeper" / "file"
    kept.write_bytes(b"x")
    kept.chmod(stat.S_IREAD)
    attempts = refuse_unlink(monkeypatch, times=2)

    remove_tree(target)

    assert len(attempts) == 2
    assert kept.read_bytes() == b"x"
    assert os.access(kept, os.W_OK)
