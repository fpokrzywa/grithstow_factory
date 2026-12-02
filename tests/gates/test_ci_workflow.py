"""S0-1 criterion 6 (CI): the workflow calls tools/gates/run_all.sh and nothing else for gates."""

from __future__ import annotations

from typing import Any, cast

from repo_support import CI_WORKFLOW, load_yaml_mapping

DIRECT_GATE_TOOLS: tuple[str, ...] = ("pytest", "ruff", "pyright", "mypy", "gitleaks")


def workflow_steps() -> list[dict[str, Any]]:
    assert CI_WORKFLOW.is_file(), ".github/workflows/ci.yml is not built yet"
    workflow = load_yaml_mapping(CI_WORKFLOW)
    jobs: object = workflow["jobs"]
    assert isinstance(jobs, dict) and jobs, "workflow has no jobs"
    steps: list[dict[str, Any]] = []
    for job in cast(dict[str, dict[str, Any]], jobs).values():
        steps.extend(job["steps"])
    return steps


def test_ci_runs_the_gates_through_run_all_sh() -> None:
    runs = [str(step["run"]) for step in workflow_steps() if "run" in step]

    assert any("tools/gates/run_all.sh" in command for command in runs), runs


def test_ci_calls_no_gate_tool_directly() -> None:
    runs = [str(step["run"]) for step in workflow_steps() if "run" in step]

    for command in runs:
        for tool in DIRECT_GATE_TOOLS:
            assert tool not in command.split(), f"CI calls {tool} directly: {command!r}"


def test_ci_does_not_use_gitleaks_action() -> None:
    uses = [str(step["uses"]) for step in workflow_steps() if "uses" in step]

    assert not any("gitleaks-action" in ref for ref in uses), uses


def test_ci_runs_on_linux() -> None:
    assert CI_WORKFLOW.is_file(), ".github/workflows/ci.yml is not built yet"
    jobs = load_yaml_mapping(CI_WORKFLOW)["jobs"]
    for name, job in jobs.items():
        assert str(job["runs-on"]).startswith("ubuntu"), (
            f"job {name} is not a Linux runner"
        )
