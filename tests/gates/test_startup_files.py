"""S0-1b T4: no startup file runs before the guards of run_all.sh, codex.sh and spark.sh.

Bash runs BASH_ENV (and ENV in POSIX mode) before the first line of a script when the
script is started by a plain `bash script` call or by its shebang. The guard that restarts
the script in privileged mode (`bash -p`) therefore runs too late for a call that did not
ask for privileged mode. What the scripts can guarantee is:

- the supported call, `bash -p <script>`, never runs BASH_ENV or ENV from the checkout
  (privileged mode ignores both);
- a direct call (the script's own path, through its shebang) runs no startup file either,
  because the shebang itself asks for privileged mode;
- CI and the documented call start the scripts privileged.

A plain `bash <script>` with BASH_ENV set runs the file before any script line. Nothing
inside the script can stop that, so the tests do not expect it to be stopped; they require
that the supported calls are the ones CI and the docs use.

Each test writes its startup files into a folder that stands for the checkout and makes
them create a marker file outside it. A marker means the file ran.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from repo_support import (
    CI_WORKFLOW,
    CODEX_LANE,
    REPO_ROOT,
    RUN_ALL,
    SPARK_LANE,
    git_bash,
    scrubbed_env,
)

SCRIPTS: dict[str, Path] = {
    "run_all.sh": RUN_ALL,
    "codex.sh": CODEX_LANE,
    "spark.sh": SPARK_LANE,
}
README: Path = REPO_ROOT / "README.md"


def posix(path: Path) -> str:
    return path.as_posix()


def startup_files(checkout: Path, marker_dir: Path) -> dict[str, str]:
    """Startup files that would run in a checkout, one marker each (not inside it)."""
    checkout.mkdir(parents=True, exist_ok=True)
    marker_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    for name in ("bash-env.sh", "env.sh"):
        marker = marker_dir / f"{name}.ran"
        script = checkout / name
        script.write_text(
            f"printf ran > {shlex.quote(posix(marker))}\n", encoding="utf-8"
        )
        files[name] = posix(script)
    return files


def startup_env(files: Mapping[str, str]) -> dict[str, str]:
    return scrubbed_env({"BASH_ENV": files["bash-env.sh"], "ENV": files["env.sh"]})


def markers(marker_dir: Path) -> list[str]:
    return sorted(item.name for item in marker_dir.glob("*.ran"))


@pytest.mark.parametrize("name", list(SCRIPTS), ids=list(SCRIPTS))
def test_the_privileged_call_runs_no_startup_file(tmp_path: Path, name: str) -> None:
    # Control: `bash -p <script>` ignores BASH_ENV and ENV, so the guard is reached.
    files = startup_files(tmp_path / "checkout", tmp_path / "markers")
    proc = subprocess.run(
        [git_bash(), "-p", posix(SCRIPTS[name])],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=startup_env(files),
        cwd=tmp_path,
        timeout=120,
        check=False,
    )

    assert markers(tmp_path / "markers") == [], proc.stderr
    assert "Traceback" not in proc.stderr


def direct_argv(script: str) -> list[str]:
    """Argv that starts a script the way a direct call does.

    On Windows the script is started by a wrapper. The wrapper is privileged (`bash -p`) so
    that it reads no startup file itself; the exec'd script inherits BASH_ENV and ENV, so
    whatever its own shebang does decides whether a startup file runs.
    """
    if os.name == "nt":
        return [git_bash(), "-p", "-c", 'exec "$0"', script]
    return [script]


@pytest.mark.parametrize("name", list(SCRIPTS), ids=list(SCRIPTS))
def test_a_direct_call_runs_no_startup_file(tmp_path: Path, name: str) -> None:
    # The scripts use `#!/bin/bash -p`; before S0-1b the shebang was plain `#!/bin/bash`, so BASH_ENV runs before the guard.
    # The fix is for the shebang (or the script) to make the shell privileged.
    files = startup_files(tmp_path / "checkout", tmp_path / "markers")
    subprocess.run(
        direct_argv(posix(SCRIPTS[name])),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=startup_env(files),
        cwd=tmp_path,
        timeout=120,
        check=False,
    )

    assert markers(tmp_path / "markers") == []


def test_control_a_plain_shebang_script_started_the_same_way_runs_bash_env(
    tmp_path: Path,
) -> None:
    # Control: a script with a plain `#!/bin/bash` shebang, started exactly as the direct-call
    # test starts the real scripts, must still create the BASH_ENV marker. If it does not,
    # the direct-call test above passes for the wrong reason and proves nothing.
    files = startup_files(tmp_path / "checkout", tmp_path / "markers")
    control_dir = tmp_path / "control"
    control_dir.mkdir(parents=True, exist_ok=True)
    control = control_dir / "plain-shebang.sh"
    control.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8", newline="\n")
    if os.name != "nt":
        control.chmod(0o755)
    proc = subprocess.run(
        direct_argv(posix(control)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=startup_env(files),
        cwd=tmp_path,
        timeout=120,
        check=False,
    )

    assert "bash-env.sh.ran" in markers(tmp_path / "markers"), proc.stderr


def _ci_run_lines() -> list[str]:
    workflow = cast(
        dict[str, Any], yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    )
    lines: list[str] = []
    for job in cast(dict[str, dict[str, Any]], workflow["jobs"]).values():
        for step in cast(list[dict[str, Any]], job["steps"]):
            run = step.get("run")
            if isinstance(run, str):
                lines.extend(run.splitlines())
    return lines


def _launch_lines(lines: list[str]) -> list[str]:
    return [line.strip() for line in lines if any(name in line for name in SCRIPTS)]


def test_ci_starts_every_lane_and_gate_script_privileged() -> None:
    # Hole today: the workflow runs `bash tools/gates/run_all.sh`, which is not privileged.
    launches = _launch_lines(_ci_run_lines())
    assert launches, "ci.yml starts none of the scripts"
    for line in launches:
        assert line.startswith("bash -p "), f"not privileged: {line}"


def test_the_documented_calls_start_every_script_privileged() -> None:
    # Hole today: README.md documents `bash tools/...` for the gate and both lanes.
    documented = [
        line.strip()
        for line in README.read_text(encoding="utf-8").splitlines()
        if "bash " in line and any(name in line for name in SCRIPTS)
    ]
    assert documented, "README.md documents none of the scripts"
    for line in documented:
        assert "bash -p " in line, f"documented without privileged mode: {line}"


# --- S0-1b U4: the shell of every ci.yml run step is privileged bash ----------------------
# GitHub runs a run step with `bash -e {0}` unless the step, its job or the workflow names
# another shell. Plain bash reads BASH_ENV before the first line, so the effective shell of
# every run step must be the privileged form (bash -p), whichever level sets it. The
# simulation runs each effective template the way the runner does, with BASH_ENV set.
DEFAULT_CI_SHELL = "bash -e {0}"  # what GitHub runs for a run step that names no shell


def _run_shell(scope: Mapping[str, Any]) -> str | None:
    defaults = scope.get("defaults")
    if not isinstance(defaults, dict):
        return None
    run = cast(dict[str, Any], defaults).get("run")
    if not isinstance(run, dict):
        return None
    shell = cast(dict[str, Any], run).get("shell")
    return shell if isinstance(shell, str) else None


def ci_run_shells() -> list[tuple[str, str]]:
    """(where, effective shell template) for every run step of ci.yml."""
    workflow = cast(
        dict[str, Any], yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    )
    workflow_shell = _run_shell(workflow)
    found: list[tuple[str, str]] = []
    jobs = cast(dict[str, dict[str, Any]], workflow["jobs"])
    for job_name, job in jobs.items():
        job_shell = _run_shell(job)
        steps = cast(list[dict[str, Any]], job["steps"])
        for number, step in enumerate(steps, start=1):
            if not isinstance(step.get("run"), str):
                continue
            named = step.get("shell")
            shell = named if isinstance(named, str) else job_shell or workflow_shell
            found.append((f"{job_name} step {number}", shell or DEFAULT_CI_SHELL))
    return found


def is_privileged_bash(template: str) -> bool:
    words = shlex.split(template)
    return bool(words) and Path(words[0]).name == "bash" and "-p" in words[1:]


CI_SHELLS: list[tuple[str, str]] = ci_run_shells()


def test_ci_has_run_steps_to_check() -> None:
    assert CI_SHELLS, "ci.yml has no run step"


@pytest.mark.parametrize(
    ("where", "template"), CI_SHELLS, ids=[where for where, _ in CI_SHELLS]
)
def test_every_ci_run_step_uses_privileged_bash(where: str, template: str) -> None:
    # Hole today: ci.yml names no shell, so each run step is ordinary bash.
    assert is_privileged_bash(template), f"{where}: effective shell {template!r}"


def run_under_template(
    template: str, script: Path, files: Mapping[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    """The runner's call for one step: the template with its shell replaced by Git bash."""
    words = shlex.split(template)
    words[0] = git_bash()
    argv = [posix(script) if word == "{0}" else word for word in words]
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=startup_env(files),
        cwd=cwd,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    ("where", "template"), CI_SHELLS, ids=[where for where, _ in CI_SHELLS]
)
def test_a_ci_run_step_runs_no_startup_file(
    tmp_path: Path, where: str, template: str
) -> None:
    # Hole today: the effective shell is plain bash, which runs BASH_ENV before the step.
    files = startup_files(tmp_path / "checkout", tmp_path / "markers")
    step = tmp_path / "step.sh"
    step.write_text("exit 0\n", encoding="utf-8", newline="\n")
    run_under_template(template, step, files, tmp_path)

    assert markers(tmp_path / "markers") == [], f"{where}: {template!r} ran a file"


def test_control_the_default_ci_shell_runs_bash_env(tmp_path: Path) -> None:
    # Control: the shell GitHub uses for a run step with no shell named runs BASH_ENV, so
    # the simulation above can see a startup file when one runs.
    files = startup_files(tmp_path / "checkout", tmp_path / "markers")
    step = tmp_path / "step.sh"
    step.write_text("exit 0\n", encoding="utf-8", newline="\n")
    run_under_template(DEFAULT_CI_SHELL, step, files, tmp_path)

    assert "bash-env.sh.ran" in markers(tmp_path / "markers")
