"""LV-fix attempt 2, AC12: `python -m grithstow.gates` has no bare `linnake` alias.

`--project linnake` is an unknown project (a missing profile is an error, no Linnake
host); `--project fpokrzywa/linnake` uses the fpokrzywa/linnake profile. The gate tools
are not run: only the boundary gate is asked for, and the CI host is a recorder.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest
from loop_kit import REPO_ROOT, git, write_text
from lv_fix_kit import isolate_git, make_factory_root, make_product, passing_report

import grithstow.gates.cli as cli
import grithstow.gates.runner as gates_runner
import grithstow.prs.gh as gh_module
from grithstow.gates import GateReport


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


def make_worktree(root: Path) -> Path:
    tree = root / "tree"
    tree.mkdir()
    git(tree, "init", "-q", "-b", "main")
    git(tree, "config", "user.name", "LV Fixture")
    git(tree, "config", "user.email", "fixture@example.invalid")
    write_text(tree / "a.txt", "one\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "base")
    return tree


def boundary_result(tmp_path: Path, project: str) -> dict[str, Any]:
    tree = make_worktree(tmp_path)
    out = tmp_path / "out" / "report.json"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GRITHSTOW_")
    }
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "grithstow.gates.cli",
            str(tree),
            "--only",
            "boundary",
            "--project",
            project,
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=120,
        check=False,
    )
    assert out.exists(), done.stdout + done.stderr
    report = cast("dict[str, Any]", json.loads(out.read_text(encoding="utf-8")))
    (result,) = [r for r in report["results"] if r["gate"] == "boundary"]
    return cast("dict[str, Any]", result)


def test_ac12_a_bare_linnake_project_has_no_profile(tmp_path: Path) -> None:
    result = boundary_result(tmp_path, "linnake")

    assert result["status"] == "error"
    assert "profile" in result["detail"]


def test_ac12_the_fpokrzywa_linnake_project_uses_its_profile(tmp_path: Path) -> None:
    result = boundary_result(tmp_path, "fpokrzywa/linnake")

    assert result["status"] != "error", result["detail"]


class HostSpy:
    repos: ClassVar[list[str]] = []

    def __init__(self, repo: str) -> None:
        HostSpy.repos.append(repo)


def ci_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project: str
) -> tuple[list[str], list[str | None]]:
    tree = make_worktree(tmp_path)
    HostSpy.repos = []
    projects: list[str | None] = []

    def fake_run_gates(worktree: Path, **kwargs: Any) -> GateReport:
        projects.append(cast("str | None", kwargs["project"]))
        return passing_report(
            project, "DUM-1", "0" * 40, git(worktree, "rev-parse", "HEAD"), "ci"
        )

    monkeypatch.setattr(cli, "run_gates", fake_run_gates)
    monkeypatch.setattr(gh_module, "GhPrHost", HostSpy)
    cli.main(
        [
            str(tree),
            "--stage",
            "ci",
            "--project",
            project,
            "--out",
            str(tmp_path / "out" / "report.json"),
        ]
    )
    return HostSpy.repos, projects


def test_ac12_a_bare_linnake_project_gets_no_linnake_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos, projects = ci_hosts(tmp_path, monkeypatch, "linnake")

    assert "fpokrzywa/linnake" not in repos
    assert projects == ["linnake"]


def test_ac12_the_fpokrzywa_linnake_project_gets_its_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos, projects = ci_hosts(tmp_path, monkeypatch, "fpokrzywa/linnake")

    assert repos == ["fpokrzywa/linnake"]
    assert projects == ["fpokrzywa/linnake"]


def test_ac12_the_help_text_names_no_bare_alias() -> None:
    text = cli.build_parser().format_help().lower()

    assert "bare linnake" not in text
    assert "linnake" not in text.replace("fpokrzywa/linnake", "")


# ---- AC16: a local/<key> project has no CI host ---------------------------------------

LOCAL_NAME = "local/scratchprod"


def test_ac16_stage_ci_refuses_a_local_project_before_any_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree = make_worktree(tmp_path)
    HostSpy.repos = []
    reached: list[str | None] = []

    def fake_run_gates(worktree: Path, **kwargs: Any) -> GateReport:
        reached.append(cast("str | None", kwargs["project"]))
        return passing_report(
            LOCAL_NAME, "DUM-1", "0" * 40, git(worktree, "rev-parse", "HEAD"), "ci"
        )

    monkeypatch.setattr(cli, "run_gates", fake_run_gates)
    monkeypatch.setattr(gh_module, "GhPrHost", HostSpy)

    code = cli.main(
        [
            str(tree),
            "--stage",
            "ci",
            "--project",
            LOCAL_NAME,
            "--out",
            str(tmp_path / "out" / "report.json"),
        ]
    )

    assert HostSpy.repos == [], "a GitHub host was built for a local project"
    assert reached == []
    assert code != 0
    assert capsys.readouterr().out.strip(), "the refusal gave no message"


def test_ac16_stage_local_still_works_for_a_local_project_with_its_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    product = make_product(tmp_path / "product")
    factory = make_factory_root(
        tmp_path, {"scratchprod": (product.repo, None)}, product.work_root
    )
    monkeypatch.setattr(gates_runner, "default_factory_root", lambda: factory)
    tree = make_worktree(tmp_path)
    out = tmp_path / "out" / "report.json"

    cli.main(
        [
            str(tree),
            "--stage",
            "local",
            "--only",
            "boundary",
            "--project",
            LOCAL_NAME,
            "--out",
            str(out),
        ]
    )

    report = cast("dict[str, Any]", json.loads(out.read_text(encoding="utf-8")))
    (result,) = [r for r in report["results"] if r["gate"] == "boundary"]
    assert result["status"] != "error", result["detail"]
