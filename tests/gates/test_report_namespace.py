"""S0-1 R9: nothing but a full run for the same commit may write a canonical report.

`<state>/gates/<sha>.json` is the report a commit is certified by. A partial run, or an
explicit --out, may not write any `<sha>.json` inside a state gates folder, for any
commit (not only the current one), and may never replace an existing canonical report;
only a complete run for that same commit may write its own. Refused runs exit 2 and
leave the target untouched. Other names and folders stay free.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import GateRun, Repo
from s01_support import (
    FakeTools,
    commit_files,
    commit_green_project,
    make_fake_tools,
    run_gate_cli,
    set_green_specs,
)

SENTINEL = '{"sentinel": true}\n'
ARBITRARY = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def two_commits(repo: Repo) -> tuple[str, str]:
    """(older, head): two commits of a clean project."""
    older = commit_files(repo, {"clean.py": "value = 1\n"}, "first")
    head = commit_files(repo, {"clean.py": "value = 2\n"}, "second")
    assert older != head
    return older, head


def canonical_names(other: str) -> dict[str, str]:
    return {
        "other-commit": f"{other}.json",
        "arbitrary-sha": f"{ARBITRARY}.json",
        "upper-case": f"{other.upper()}.json",
    }


@pytest.mark.parametrize("name", ["other-commit", "arbitrary-sha", "upper-case"])
def test_a_partial_run_may_not_write_any_sha_json_in_the_state_folder(
    name: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    repo = new_repo(f"namespace-{name}")
    other, _head = two_commits(repo)
    gates = tmp_path / "state" / "gates"
    gates.mkdir(parents=True)
    existing = gates / f"{other}.json"
    existing.write_text(SENTINEL, encoding="utf-8")
    target = gates / canonical_names(other)[name]

    result = run_gates(repo.path, only=["forbidden_source"], out=target)

    assert result.returncode == 2, result.output
    assert existing.read_text(encoding="utf-8") == SENTINEL
    if target.name.lower() != existing.name.lower():
        assert not target.exists(), "a canonical-looking report was created"


def test_the_same_refusal_holds_when_the_path_is_spelled_around_the_folder(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    repo = new_repo("namespace-dotdot")
    other, _head = two_commits(repo)
    gates = tmp_path / "state" / "gates"
    gates.mkdir(parents=True)
    existing = gates / f"{other}.json"
    existing.write_text(SENTINEL, encoding="utf-8")
    spelled = Path(f"{gates}/../gates/{other}.json")

    result = run_gates(repo.path, only=["forbidden_source"], out=spelled)

    assert result.returncode == 2, result.output
    assert existing.read_text(encoding="utf-8") == SENTINEL


def test_a_full_run_may_not_write_another_commits_canonical_report(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("namespace-full-other")
    other = commit_files(repo, {"clean.py": "value = 1\n"}, "first")
    commit_green_project(repo)
    set_green_specs(fake_tools)
    state = tmp_path / "state"
    gates = state / "gates"
    gates.mkdir(parents=True)
    existing = gates / f"{other}.json"
    existing.write_text(SENTINEL, encoding="utf-8")

    result = run_gate_cli(repo.path, existing, state, [], extra_env=fake_tools.env())

    assert result.returncode == 2, result.output
    assert existing.read_text(encoding="utf-8") == SENTINEL


def test_a_full_run_replaces_its_own_commits_canonical_report(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
    fake_tools: FakeTools,
) -> None:
    # Control: the one writer that is allowed.
    repo = new_repo("namespace-full-own")
    head = commit_green_project(repo)
    set_green_specs(fake_tools)
    state = tmp_path / "state"
    gates = state / "gates"
    gates.mkdir(parents=True)
    own = gates / f"{head}.json"
    own.write_text(SENTINEL, encoding="utf-8")

    result = run_gate_cli(
        repo.path,
        own,
        state,
        ["--project", "fpokrzywa/linnake"],
        extra_env=fake_tools.env(),
    )

    assert result.returncode == 0, result.output
    report = json.loads(own.read_text(encoding="utf-8"))
    assert report["head_sha"] == head
    assert report["passed"] is True


def test_a_partial_run_may_still_write_partial_and_free_names(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # Control: only <sha>.json is reserved in a state gates folder.
    repo = new_repo("namespace-free")
    _other, head = two_commits(repo)
    gates = tmp_path / "state" / "gates"
    gates.mkdir(parents=True)
    targets = [
        gates / f"{head}.partial.json",
        gates / "notes.json",
        tmp_path / "elsewhere" / "report.json",
    ]

    for target in targets:
        result = run_gates(repo.path, only=["forbidden_source"], out=target)

        assert result.returncode == 0, f"{target.name}: {result.output}"
        assert target.is_file(), target


def test_a_partial_run_may_not_replace_the_current_commits_canonical_report(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # Control: this refusal already existed for the current commit.
    repo = new_repo("namespace-own")
    _other, head = two_commits(repo)
    gates = tmp_path / "state" / "gates"
    gates.mkdir(parents=True)
    own = gates / f"{head}.json"
    own.write_text(SENTINEL, encoding="utf-8")

    result = run_gates(repo.path, only=["forbidden_source"], out=own)

    assert result.returncode == 2, result.output
    assert own.read_text(encoding="utf-8") == SENTINEL
