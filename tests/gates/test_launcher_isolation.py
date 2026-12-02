"""S0-1 R4: run_all.sh starts nothing from the checkout, and starts Python isolated.

The launcher picks its interpreter before Python can validate anything, so it must not
run a candidate that lives in the worktree or comes from a relative PATH entry (the
current folder, an empty entry, `bin`), neither as a probe nor to run the gates, and not
from GRITHSTOW_PYTHON either. It also starts the interpreter so that the caller's
PYTHONPATH, PYTHONHOME and PYTHONSTARTUP have no effect on it (-I, or an equivalent).

Planted interpreters are shell scripts that only append a line to a marker file outside
the worktree; the safe interpreter is a wrapper around the test's own Python, in a
folder outside every worktree.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from repo_support import RUN_ALL, Repo, read_json_object, run_bash, scrubbed_env
from s01_support import commit_files

PLANTED_NAMES = ("python3", "python")


@dataclass(frozen=True, slots=True)
class Launch:
    worktree: Path
    safe_bin: Path
    marker: Path
    out: Path
    state: Path


def write_script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    os.chmod(path, 0o755)


def marker_script(marker: Path) -> str:
    return f'#!/bin/sh\nprintf "ran\\n" >> "{marker.as_posix()}"\nexit 0\n'


def safe_wrapper() -> str:
    return f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n'


@pytest.fixture
def launch(new_repo: Callable[[str], Repo], tmp_path: Path) -> Launch:
    marker = tmp_path / "planted-ran.txt"
    repo = new_repo("launcher")
    planted = marker_script(marker)
    files: dict[str, str] = {"src/app.py": "VALUE = 1\n"}
    for name in PLANTED_NAMES:
        files[name] = planted
        files[f"bin/{name}"] = planted
    commit_files(repo, files)
    safe_bin = tmp_path / "safe-bin"
    for name in PLANTED_NAMES:
        write_script(safe_bin / name, safe_wrapper())
    return Launch(
        worktree=repo.path,
        safe_bin=safe_bin,
        marker=marker,
        out=tmp_path / "report.json",
        state=tmp_path / "state",
    )


def environment(
    launch: Launch, front: Sequence[str], extra: Mapping[str, str] | None = None
) -> dict[str, str]:
    """No GRITHSTOW_PYTHON; PATH is `front`, the safe folder, then the host's PATH."""
    env = scrubbed_env()
    env.pop("GRITHSTOW_PYTHON", None)
    path_key = next((key for key in env if key.upper() == "PATH"), "PATH")
    host_path = env.pop(path_key, "")
    env["PATH"] = os.pathsep.join([*front, str(launch.safe_bin), host_path])
    env["GRITHSTOW_STATE"] = str(launch.state)
    env.update(extra or {})
    return env


def run_launcher(
    launch: Launch, env: Mapping[str, str], *, cwd: Path
) -> tuple[int, str, dict[str, object] | None]:
    proc = run_bash(
        RUN_ALL,
        [str(launch.worktree), "--out", str(launch.out), "--only", "forbidden_source"],
        env=env,
        cwd=cwd,
    )
    report = read_json_object(launch.out)
    return proc.returncode, proc.stdout + proc.stderr, report


def assert_ran_safely(
    launch: Launch, code: int, output: str, report: dict[str, object] | None
) -> None:
    assert not launch.marker.exists(), "an interpreter from the checkout ran"
    assert code == 0, output
    assert report is not None, output


def test_the_gates_run_with_a_safe_interpreter_found_on_path(
    launch: Launch, tmp_path: Path
) -> None:
    # Control: with no planted entry in front the launcher still finds its Python.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    code, output, report = run_launcher(launch, environment(launch, []), cwd=elsewhere)

    assert_ran_safely(launch, code, output, report)


def test_an_absolute_path_entry_inside_the_worktree_is_never_run(
    launch: Launch, tmp_path: Path
) -> None:
    env = environment(launch, [str(launch.worktree / "bin")])

    code, output, report = run_launcher(launch, env, cwd=tmp_path)

    assert_ran_safely(launch, code, output, report)


@pytest.mark.parametrize(
    "entry", ["bin", ".", ""], ids=["relative-bin", "dot", "empty"]
)
def test_a_relative_or_empty_path_entry_is_never_run(
    entry: str, launch: Launch
) -> None:
    # The launcher is started in the worktree, so these entries point into it.
    env = environment(launch, [entry])

    code, output, report = run_launcher(launch, env, cwd=launch.worktree)

    assert_ran_safely(launch, code, output, report)


def test_a_relative_entry_outside_the_worktree_is_never_run(
    launch: Launch, tmp_path: Path
) -> None:
    other = tmp_path / "launch-folder"
    for name in PLANTED_NAMES:
        write_script(other / "bin" / name, marker_script(launch.marker))
    env = environment(launch, ["bin"])

    code, output, report = run_launcher(launch, env, cwd=other)

    assert_ran_safely(launch, code, output, report)


@pytest.mark.parametrize("setting", ["absolute", "relative", "bare-name"], ids=str)
def test_a_python_named_by_the_caller_inside_the_checkout_is_never_run(
    setting: str, launch: Launch, tmp_path: Path
) -> None:
    value = {
        "absolute": str(launch.worktree / "bin" / "python3"),
        "relative": "bin/python3",
        "bare-name": "python3",
    }[setting]
    front = [str(launch.worktree / "bin")] if setting == "bare-name" else []
    env = environment(launch, front, {"GRITHSTOW_PYTHON": value})
    cwd = launch.worktree if setting == "relative" else tmp_path

    run_launcher(launch, env, cwd=cwd)

    assert not launch.marker.exists(), (
        f"GRITHSTOW_PYTHON={value} ran a program from the checkout"
    )


def test_an_absolute_python_outside_the_checkout_is_used(
    launch: Launch, tmp_path: Path
) -> None:
    # Control: an explicit interpreter outside the checkout works as before.
    chosen = str(launch.safe_bin / "python3")
    env = environment(launch, [], {"GRITHSTOW_PYTHON": chosen})

    code, output, report = run_launcher(launch, env, cwd=tmp_path)

    assert_ran_safely(launch, code, output, report)


def test_a_caller_pythonpath_does_not_reach_the_interpreter(
    launch: Launch, tmp_path: Path
) -> None:
    planted = tmp_path / "planted-path"
    planted.mkdir()
    ran = launch.marker.as_posix()
    (planted / "sitecustomize.py").write_text(
        f'open("{ran}", "a").write("ran")\n', encoding="utf-8"
    )
    startup = tmp_path / "startup.py"
    startup.write_text(f'open("{ran}", "a").write("ran")\n', encoding="utf-8")
    env = environment(
        launch,
        [],
        {
            "GRITHSTOW_PYTHON": sys.executable,
            "PYTHONPATH": str(planted),
            "PYTHONSTARTUP": str(startup),
        },
    )

    code, output, report = run_launcher(launch, env, cwd=tmp_path)

    assert_ran_safely(launch, code, output, report)


def test_a_caller_pythonhome_does_not_break_or_steer_the_interpreter(
    launch: Launch, tmp_path: Path
) -> None:
    # A bogus PYTHONHOME stops any interpreter that honours it from starting at all.
    env = environment(
        launch,
        [],
        {
            "GRITHSTOW_PYTHON": sys.executable,
            "PYTHONHOME": str(tmp_path / "no-such-python-home"),
        },
    )

    code, output, report = run_launcher(launch, env, cwd=tmp_path)

    assert_ran_safely(launch, code, output, report)
