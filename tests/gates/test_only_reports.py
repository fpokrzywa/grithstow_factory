"""S0-1 B12: a partial run never produces a passing canonical report.

A run with --only writes <head>.partial.json (never <head>.json), its report has
passed=false, and its exit code still reflects the requested gates. Only a complete gate
set can write the canonical <head>.json as passed. The full green run is the control.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from repo_support import FORBIDDEN_TERMS, RUN_ALL, Repo, run_bash, scrubbed_env
from s01_support import (
    FakeTools,
    coverage_json,
    make_fake_tools,
    pyproject_text,
    pyright_report,
)

GATE_RESULT_PASSING = {"pass", "not_applicable"}
S01_GATES = {"lint", "types", "tests", "secrets", "licenses", "forbidden_source"}


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def run_default(
    repo: Repo,
    state: Path,
    *,
    only: str | None,
    extra_env: dict[str, str],
    project: str | None = None,
) -> CompletedProcess[str]:
    """run_all.sh with no --out, so the report goes to the state folder."""
    env = scrubbed_env(
        {
            "GRITHSTOW_STATE": str(state),
            "GRITHSTOW_PYTHON": sys.executable,
            **extra_env,
        }
    )
    args = [str(repo.path)]
    if only is not None:
        args += ["--only", only]
    if project is not None:
        args += ["--project", project]
    return run_bash(RUN_ALL, args, env=env)


def test_only_run_writes_a_partial_report_and_no_canonical_one(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("partial-report")
    repo.write("clean.py", "value = 1\n")
    head = repo.commit()
    state = tmp_path / "state"

    proc = run_default(repo, state, only="forbidden_source", extra_env={})

    partial = state / "gates" / f"{head}.partial.json"
    assert partial.is_file(), proc.stdout + proc.stderr
    assert not (state / "gates" / f"{head}.json").exists()
    report = json.loads(partial.read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_only_run_leaves_an_existing_canonical_report_untouched(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("canonical-untouched")
    repo.write("clean.py", "value = 1\n")
    head = repo.commit()
    state = tmp_path / "state"
    canonical = state / "gates" / f"{head}.json"
    canonical.parent.mkdir(parents=True)
    sentinel = '{"sentinel": true}\n'
    canonical.write_text(sentinel, encoding="utf-8")

    run_default(repo, state, only="forbidden_source", extra_env={})

    assert canonical.read_text(encoding="utf-8") == sentinel


def test_only_run_exit_code_follows_the_requested_gate(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("partial-red")
    repo.write("module_import.py", f"import {FORBIDDEN_TERMS[0]}\n")
    repo.commit()

    proc = run_default(repo, tmp_path / "state", only="forbidden_source", extra_env={})

    assert proc.returncode == 1, proc.stdout + proc.stderr


def test_full_green_run_writes_the_canonical_report(
    new_repo: Callable[[str], Repo], tmp_path: Path, fake_tools: FakeTools
) -> None:
    repo = new_repo("full-green")
    repo.write("pyproject.toml", pyproject_text([]))
    repo.write(
        "uv.lock",
        'version = 1\nrequires-python = "==3.12.*"\n\n'
        '[[package]]\nname = "fixture"\nversion = "0.0.1"\n'
        'source = { virtual = "." }\n\n'
        "[package.metadata]\nrequires-dist = []\n",
    )
    repo.write("src/app.py", "VALUE = 1\n")
    repo.write("tests/test_ok.py", "def test_ok() -> None:\n    assert True\n")
    head = repo.commit()
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec("ruff", "check", stdout="[]")
    fake_tools.set_spec("ruff", "format", stdout="")
    fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    # Changed for S0-1 R6 and R11: a full green run needs a pyright summary and a
    # coverage report (the old fixture supplied neither and still expected a pass).
    fake_tools.set_spec("pyright", "run", stdout=pyright_report())
    fake_tools.set_spec("pytest", "--version", stdout="pytest 9.2.0\n")
    fake_tools.set_spec(
        "pytest", "run", stdout="1 passed\n", coverage=coverage_json(91.5)
    )
    state = tmp_path / "state"

    proc = run_default(
        repo,
        state,
        only=None,
        extra_env=fake_tools.env(),
        project="fpokrzywa/linnake",
    )

    canonical = state / "gates" / f"{head}.json"
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert canonical.is_file(), proc.stdout + proc.stderr
    report = json.loads(canonical.read_text(encoding="utf-8"))
    assert report["passed"] is True
    names = {item["gate"] for item in report["results"]}
    assert names == {*S01_GATES, "boundary"}, names
    for item in report["results"]:
        if item["gate"] == "boundary":
            # A product profile: the factory's own exemptions would be stale in
            # this scratch tree, so the run is not made as the factory.
            assert item["status"] == "pass", item
            continue
        assert item["status"] in GATE_RESULT_PASSING, item
