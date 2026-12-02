"""S0-1b T5: the factory .venv exception applies to the resolved target, not only the name.

run_all.sh lets the running factory use a Python from its own .venv (the name is inside
.venv). The exception must hold for where the link really points: a file link inside .venv
that resolves to a tracked program in the checkout is refused before anything starts. The
real .venv layout (uv or venv: a launcher or a link that leaves the checkout) keeps
working.

Each test works on a committed copy of this factory, and runs the copy's own run_all.sh,
so the copy is the running factory and the .venv exception is in play. The tracked
program is a shell script that writes a marker file; a marker means it ran. Links are
made without privileges: a hard link on Windows (a file symlink needs Developer Mode or
elevation), a symlink elsewhere.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from repo_support import GateRun, git, read_json_object, run_bash, scrubbed_env
from s01_support import copy_factory

from grithstow.gates.environment import Host
from grithstow.gates.models import GateError

PROBE = "tools/gates/probe.sh"


def posix(path: Path) -> str:
    return path.as_posix()


def commit_probe(copy: Path, marker: Path) -> Path:
    """A tracked, executable program in the copy that writes `marker` when it runs."""
    probe = copy / PROBE
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_bytes(
        f"#!/bin/sh\nprintf ran > {shlex.quote(posix(marker))}\n".encode()
    )
    os.chmod(probe, 0o755)
    git(copy, "add", "-A")
    git(copy, "update-index", "--chmod=+x", "--", PROBE)
    git(copy, "commit", "-q", "-m", "probe program")
    return probe


def copy_run(copy: Path, python: Path, state: Path, out: Path) -> GateRun:
    """The copy's own run_all.sh (the copy is then the running factory), licenses only."""
    env = scrubbed_env({"GRITHSTOW_STATE": str(state), "GRITHSTOW_PYTHON": str(python)})
    script = copy / "tools" / "gates" / "run_all.sh"
    proc = run_bash(
        script,
        [str(copy), "--out", str(out), "--only", "licenses"],
        env=env,
        cwd=copy,
    )
    return GateRun(
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        out_path=out,
        report=read_json_object(out),
    )


def link_to(target: Path, link: Path) -> None:
    """A file link to `target`: a hard link on Windows (no privilege), a symlink elsewhere."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.link(target, link)
    else:
        os.symlink(target, link)


@pytest.mark.parametrize(
    "link_name",
    ["bin/python", "Scripts/python.exe", "lib/deep/tool"],
    ids=["bin-python", "scripts-python-exe", "deep-name"],
)
def test_a_link_in_venv_to_a_tracked_program_is_refused(
    tmp_path: Path, link_name: str
) -> None:
    # Hole today: the own-factory exception checks only the link's folder (inside .venv),
    # never the file it resolves to, so the tracked probe starts and writes the marker.
    marker = tmp_path / f"{link_name.replace('/', '-')}.ran"
    copy = copy_factory(tmp_path / "factory")
    probe = commit_probe(copy, marker)
    link = copy / ".venv" / link_name
    link_to(probe, link)

    result = copy_run(copy, link, tmp_path / "state", tmp_path / "report.json")

    assert not marker.exists(), "the tracked program started through the .venv link"
    assert result.returncode != 0, result.output


def test_a_real_venv_still_runs_the_gates(tmp_path: Path) -> None:
    # Control: a real venv (launcher or interpreter inside .venv, its pyvenv.cfg beside
    # it) is what the exception is for. The run must start and write its report.
    copy = copy_factory(tmp_path / "factory")
    venv = copy / ".venv"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "venv",
            "--system-site-packages",
            "--without-pip",
            str(venv),
        ],
        check=True,
        capture_output=True,
        timeout=300,
    )
    python = (
        venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"
    )
    assert python.exists(), f"venv made no interpreter at {python}"
    # The gates need the packages of this test environment; a .pth file makes them
    # visible to the new venv, as a uv-made environment would have them installed.
    site = next(venv.rglob("site-packages"))
    own = [entry for entry in sys.path if entry.endswith("site-packages")]
    (site / "zz-test-environment.pth").write_text("\n".join(own), encoding="utf-8")

    result = copy_run(copy, python, tmp_path / "state", tmp_path / "report.json")

    assert "no usable python" not in result.output, result.output
    assert result.report is not None, result.output


# --- S0-1b U5: a .venv that is itself a link is refused, wherever the link points -------
# The exception is for the running factory's real .venv. A .venv that is a symbolic link
# (POSIX) or a junction (Windows; mklink /J needs no privilege) to a folder in the checkout,
# or to one outside it, is not that folder: run_all.sh and the Python-side check refuse it.
FAKE_VENV = "tools/fakevenv"
VENV_PROGRAM = "bin/python" if os.name != "nt" else "Scripts/python.cmd"


def program_bytes(marker: Path) -> bytes:
    if os.name == "nt":
        return f'@echo off\r\necho ran> "{marker}"\r\n'.encode()
    return f"#!/bin/sh\nprintf ran > {shlex.quote(posix(marker))}\n".encode()


def write_program(folder: Path, marker: Path) -> None:
    """A program in `folder` (where VENV_PROGRAM says) that writes `marker` when it runs."""
    program = folder / VENV_PROGRAM
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_bytes(program_bytes(marker))
    if os.name != "nt":
        os.chmod(program, 0o755)


def link_folder(target: Path, link: Path) -> None:
    """A folder link: a junction on Windows (mklink /J needs no privilege), else a symlink."""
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


def host_python(
    copy: Path, work: Path, monkeypatch: pytest.MonkeyPatch, wanted: Path
) -> str:
    """The Python-side check's answer for GRITHSTOW_PYTHON = `wanted`, in the copy."""
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(wanted))
    return Host(copy, work, copy).python()


def test_a_venv_link_to_a_tracked_folder_is_refused_by_run_all(tmp_path: Path) -> None:
    # Hole today: the .venv folder name passes; the link's target is a tracked program in
    # the checkout, and the program starts through the link.
    marker = tmp_path / "tracked.ran"
    copy = copy_factory(tmp_path / "factory")
    write_program(copy / FAKE_VENV, marker)
    git(copy, "add", "-f", "-A")
    git(copy, "commit", "-q", "-m", "tracked fake venv")
    link_folder(copy / FAKE_VENV, copy / ".venv")

    result = copy_run(
        copy,
        copy / ".venv" / VENV_PROGRAM,
        tmp_path / "state",
        tmp_path / "report.json",
    )

    assert not marker.exists(), "a tracked program started through a .venv link"
    assert result.returncode != 0, result.output


def test_a_venv_link_to_a_folder_outside_the_checkout_is_refused_by_run_all(
    tmp_path: Path,
) -> None:
    # Hole today: the link's target is outside the checkout, so it is accepted as a venv.
    marker = tmp_path / "outside.ran"
    outside = tmp_path / "outside-venv"
    write_program(outside, marker)
    copy = copy_factory(tmp_path / "factory")
    link_folder(outside, copy / ".venv")

    result = copy_run(
        copy,
        copy / ".venv" / VENV_PROGRAM,
        tmp_path / "state",
        tmp_path / "report.json",
    )

    assert not marker.exists(), "a program outside the checkout started through a link"
    assert result.returncode != 0, result.output


def test_a_venv_link_to_a_tracked_folder_is_refused_by_the_python_side_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hole today: the Python-side exception checks the link's folder, not where it leads.
    copy = copy_factory(tmp_path / "factory")
    write_program(copy / FAKE_VENV, tmp_path / "tracked.ran")
    link_folder(copy / FAKE_VENV, copy / ".venv")

    with pytest.raises(GateError):
        host_python(copy, tmp_path / "work", monkeypatch, copy / ".venv" / VENV_PROGRAM)


def test_a_venv_link_to_a_folder_outside_is_refused_by_the_python_side_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hole today: the target is outside the checkout, so the link is accepted as a venv.
    outside = tmp_path / "outside-venv"
    write_program(outside, tmp_path / "outside.ran")
    copy = copy_factory(tmp_path / "factory")
    link_folder(outside, copy / ".venv")

    with pytest.raises(GateError):
        host_python(copy, tmp_path / "work", monkeypatch, copy / ".venv" / VENV_PROGRAM)


def test_control_a_real_venv_is_accepted_by_the_python_side_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Control: a real .venv directory (not a link) keeps its interpreter as the tools' python.
    copy = copy_factory(tmp_path / "factory")
    venv = copy / ".venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)],
        check=True,
        capture_output=True,
        timeout=300,
    )
    python = (
        venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"
    )

    found = host_python(copy, tmp_path / "work", monkeypatch, python)

    assert os.path.samefile(found, python), found
