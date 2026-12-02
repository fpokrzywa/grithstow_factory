"""S0-1c Y1: a stale uv.lock must reach the gates, which then name the rule.

A barred dependency added to pyproject.toml, with its import, and a uv.lock that was not
refreshed used to stop the job at `uv sync --locked`: the gate step never ran, so CI was
red without naming the denylist rule. The environment step must install what the lock
records (--frozen: no failure on a stale lock, no change to it), nothing between that
step and the gate step may fail on a stale lock, and the gates then fail naming the
barred source and license.lock_stale. A malformed or a missing lock still fails.

The workflow is read as data. `stale_lock_hazards` is the check; the mutant tests prove it
sees each way the job could stop early, so the check on the real file means something.
"""

from __future__ import annotations

import copy
import shlex
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from repo_support import (
    CI_WORKFLOW,
    FORBIDDEN_TERMS,
    GateRun,
    Repo,
    gate_findings,
    load_yaml_mapping,
)
from s01_support import commit_files, license_result, pyproject_text

# uv commands that read or write the project's lock unless told not to
LOCK_READERS = frozenset({"sync", "run", "export", "tree", "lock", "add", "remove"})
FROZEN_FLAGS = frozenset({"--frozen"})
TRUTHY = frozenset({"1", "true", "yes", "on"})
GATE_SCRIPT = "tools/gates/run_all.sh"

OLD_LOCK = (
    "version = 1\n"
    'requires-python = "==3.12.*"\n\n'
    "[[package]]\n"
    'name = "fixture"\n'
    'version = "0.0.1"\n'
    'source = { virtual = "." }\n\n'
    "[package.metadata]\n"
    "requires-dist = []\n"
)


def workflow_data() -> dict[str, Any]:
    assert CI_WORKFLOW.is_file(), ".github/workflows/ci.yml is not built yet"
    return load_yaml_mapping(CI_WORKFLOW)


def job_steps(workflow: Mapping[str, Any]) -> list[dict[str, Any]]:
    jobs = cast(dict[str, dict[str, Any]], workflow["jobs"])
    assert len(jobs) == 1, "the check expects one job"
    return cast(list[dict[str, Any]], next(iter(jobs.values()))["steps"])


def job_env(workflow: Mapping[str, Any]) -> dict[str, Any]:
    jobs = cast(dict[str, dict[str, Any]], workflow["jobs"])
    return cast(dict[str, Any], next(iter(jobs.values())).get("env", {}))


def uv_commands(step: Mapping[str, Any]) -> list[list[str]]:
    """Every uv command line of a run step, as words after `uv`."""
    run = step.get("run")
    found: list[list[str]] = []
    if not isinstance(run, str):
        return found
    for line in run.splitlines():
        words = shlex.split(line, comments=True)
        for index, word in enumerate(words):
            if word == "uv" or word.endswith("/uv"):
                found.append(words[index + 1 :])
    return found


def env_flag(env: Mapping[str, Any], name: str) -> bool:
    return str(env.get(name, "")).strip().lower() in TRUTHY


def stale_lock_hazards(workflow: Mapping[str, Any]) -> list[str]:
    """Why a stale lock would stop the job before the gate step, or change the lock."""
    steps = job_steps(workflow)
    gate_at = next(
        (
            index
            for index, step in enumerate(steps)
            if GATE_SCRIPT in str(step.get("run", ""))
        ),
        None,
    )
    sync_at = next(
        (
            index
            for index, step in enumerate(steps)
            if any(words[:1] == ["sync"] for words in uv_commands(step))
        ),
        None,
    )
    problems: list[str] = []
    if gate_at is None or sync_at is None or sync_at > gate_at:
        return ["the workflow has no uv sync step before the gate step"]
    if env_flag(job_env(workflow), "UV_LOCKED"):
        problems.append("UV_LOCKED is set for the job")
    frozen_job = env_flag(job_env(workflow), "UV_FROZEN")
    for step in steps[sync_at:gate_at]:
        step_env = cast(Mapping[str, Any], step.get("env", {}))
        if env_flag(step_env, "UV_LOCKED"):
            problems.append(f"UV_LOCKED is set in step {step.get('name')!r}")
        frozen = frozen_job or env_flag(step_env, "UV_FROZEN")
        for words in uv_commands(step):
            where = f"step {step.get('name')!r}: uv {' '.join(words)}"
            if "--locked" in words:
                problems.append(f"{where} fails on a stale lock (--locked)")
            if words[:2] == ["lock", "--check"]:
                problems.append(f"{where} fails on a stale lock (lock --check)")
            reads = bool(words) and words[0] in LOCK_READERS
            if reads and not (
                frozen or FROZEN_FLAGS & set(words) or "--no-sync" in words
            ):
                problems.append(f"{where} is not frozen: it may change the lock")
    return problems


def good_workflow() -> dict[str, Any]:
    """The workflow as it should be: the environment step frozen instead of locked."""
    workflow = copy.deepcopy(workflow_data())
    for step in job_steps(workflow):
        run = step.get("run")
        if isinstance(run, str) and "uv sync" in run:
            step["run"] = run.replace("--locked", "--frozen")
    return workflow


def step_named(workflow: Mapping[str, Any], text: str) -> dict[str, Any]:
    matches = [step for step in job_steps(workflow) if text in str(step.get("name"))]
    assert len(matches) == 1, f"expected one step named like {text!r}"
    return matches[0]


def test_ci_environment_step_installs_what_the_lock_records_frozen() -> None:
    # Hole today: the step is `uv sync --locked`, which fails on a stale lock.
    problems = stale_lock_hazards(workflow_data())

    assert problems == [], problems


def test_ci_environment_step_is_a_sync_and_not_a_resolve() -> None:
    # The step still creates the environment from the lock, outside the checkout.
    step = step_named(workflow_data(), "locked environment")
    commands = [words for words in uv_commands(step) if words[:1] == ["sync"]]

    assert len(commands) == 1, commands
    assert "--upgrade" not in commands[0] and "--refresh" not in commands[0], commands
    env = cast(dict[str, Any], step.get("env", {}))
    assert "UV_PROJECT_ENVIRONMENT" in env, "the environment must stay outside the tree"


def test_the_check_accepts_the_frozen_workflow() -> None:
    # Control for the mutants below: the starting point has no hazard.
    assert stale_lock_hazards(good_workflow()) == []


def mutate_locked_flag(workflow: dict[str, Any]) -> None:
    step = step_named(workflow, "locked environment")
    step["run"] = str(step["run"]).replace("--frozen", "--locked")


def mutate_unfrozen(workflow: dict[str, Any]) -> None:
    step = step_named(workflow, "locked environment")
    step["run"] = str(step["run"]).replace("--frozen ", "")


def mutate_lock_check_between(workflow: dict[str, Any]) -> None:
    steps = job_steps(workflow)
    gate_at = next(i for i, s in enumerate(steps) if GATE_SCRIPT in str(s.get("run")))
    steps.insert(gate_at, {"name": "Check the lock", "run": "uv lock --check"})


def mutate_run_between(workflow: dict[str, Any]) -> None:
    steps = job_steps(workflow)
    gate_at = next(i for i, s in enumerate(steps) if GATE_SCRIPT in str(s.get("run")))
    steps.insert(gate_at, {"name": "Warm up", "run": "uv run python -c pass"})


def mutate_second_locked_sync_between(workflow: dict[str, Any]) -> None:
    steps = job_steps(workflow)
    gate_at = next(i for i, s in enumerate(steps) if GATE_SCRIPT in str(s.get("run")))
    steps.insert(gate_at, {"name": "Sync again", "run": "uv sync --locked"})


def mutate_env_locked(workflow: dict[str, Any]) -> None:
    jobs = cast(dict[str, dict[str, Any]], workflow["jobs"])
    next(iter(jobs.values())).setdefault("env", {})["UV_LOCKED"] = "1"


MUTANTS: dict[str, Callable[[dict[str, Any]], None]] = {
    "locked-flag": mutate_locked_flag,
    "not-frozen": mutate_unfrozen,
    "lock-check-step": mutate_lock_check_between,
    "uv-run-step": mutate_run_between,
    "second-locked-sync": mutate_second_locked_sync_between,
    "uv-locked-env": mutate_env_locked,
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_the_check_sees_each_way_a_stale_lock_could_stop_the_job(name: str) -> None:
    workflow = good_workflow()
    MUTANTS[name](workflow)

    assert stale_lock_hazards(workflow) != [], name


def barred_tree() -> dict[str, str]:
    """A barred dependency and its import, added without refreshing uv.lock."""
    term = FORBIDDEN_TERMS[0]  # read at run time, never spelled here
    return {
        "pyproject.toml": pyproject_text([f"{term}==1.0"]),
        "uv.lock": OLD_LOCK,
        "src/app.py": f"import {term}\n",
    }


def test_barred_dependency_with_a_stale_lock_names_the_rule_and_the_stale_lock(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    # Control (holds today): the gates themselves already name both; the workflow was
    # what kept them from running.
    repo = new_repo("barred-stale-lock")
    commit_files(repo, barred_tree())

    result = run_gates(repo.path, only=["forbidden_source", "licenses"])

    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False
    barred = {item["rule"] for item in gate_findings(result.report, "forbidden_source")}
    assert {"forbidden_source.dependency", "forbidden_source.word"} <= barred, barred
    stale = {item["rule"] for item in gate_findings(result.report, "licenses")}
    assert "license.lock_stale" in stale, stale


def test_a_malformed_lock_still_fails(tmp_path: Path) -> None:
    files = {**barred_tree(), "uv.lock": "version = 1\n[[package\nname = \n"}

    result = license_result(tmp_path, files)

    assert not result.is_green, result


def test_a_missing_lock_still_fails(tmp_path: Path) -> None:
    files = {key: text for key, text in barred_tree().items() if key != "uv.lock"}

    result = license_result(tmp_path, files)

    assert not result.is_green, result
