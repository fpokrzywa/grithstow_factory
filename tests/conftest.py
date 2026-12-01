"""Shared fixtures for the tests; the helpers they use live in repo_support.py."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path

import pytest
from repo_support import (
    FAKE_CODEX_SCRIPT,
    RUN_ALL,
    FakeCodex,
    GateRun,
    Repo,
    bash_quoted_dir,
    git,
    read_json_object,
    run_bash,
    scrubbed_env,
)


@pytest.fixture
def new_repo(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Repo]:
    def make(name: str) -> Repo:
        path = tmp_path_factory.mktemp(name)
        git(path, "init", "-q", "-b", "main")
        git(path, "config", "core.autocrlf", "false")
        return Repo(path)

    return make


@pytest.fixture(autouse=True, scope="module")
def isolated_git_for_canaries(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Generator[None]:
    """tests/canaries publish through Git: give them the isolation tests/prs has.

    Module scope, because the canaries build and publish their branches in module-scoped
    fixtures. The canaries have no conftest.py of their own: this one covers them, and the
    helpers they share live in repo_support.py. The folders that
    have an isolated_git fixture of their own (tests/prs, tests/worktrees) are left alone.
    """
    if "canaries" not in request.path.parts:
        yield
        return
    global_config = tmp_path_factory.mktemp("canary-git") / "gitconfig-global"
    global_config.write_bytes(b"")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_GLOBAL", global_config.as_posix())
        patch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        patch.setenv("GIT_TERMINAL_PROMPT", "0")
        patch.delenv("GH_TOKEN", raising=False)
        patch.delenv("GITHUB_TOKEN", raising=False)
        yield


@pytest.fixture
def fake_codex(tmp_path: Path) -> FakeCodex:
    bin_dir = tmp_path / "fake-bin"
    calls_dir = tmp_path / "fake-calls"
    bin_dir.mkdir()
    calls_dir.mkdir()
    script = bin_dir / "codex"
    text = FAKE_CODEX_SCRIPT.replace("__CALLS_DIR__", bash_quoted_dir(calls_dir))
    script.write_bytes(text.encode("utf-8"))
    os.chmod(script, 0o755)
    return FakeCodex(bin_dir=bin_dir, calls_dir=calls_dir)


@pytest.fixture
def run_gates(tmp_path: Path) -> Callable[..., GateRun]:
    """Run tools/gates/run_all.sh on a worktree.

    Interface assumed by these tests: `run_all.sh <worktree> --out FILE
    --stage local|ci --only gate[,gate] [--base REF]`; the state folder comes
    from GRITHSTOW_STATE and the licenses checker python from GRITHSTOW_PYTHON.
    """
    counter = iter(range(1, 10_000))

    def run(
        worktree: Path,
        *,
        only: Sequence[str],
        base: str | None = None,
        stage: str = "local",
        out: Path | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> GateRun:
        out_path = out if out is not None else tmp_path / f"report-{next(counter)}.json"
        args = [
            str(worktree),
            "--out",
            str(out_path),
            "--stage",
            stage,
            "--only",
            ",".join(only),
        ]
        if base is not None:
            args += ["--base", base]
        env = scrubbed_env(
            {
                "GRITHSTOW_STATE": str(tmp_path / "state"),
                "GRITHSTOW_PYTHON": sys.executable,
                **(extra_env or {}),
            }
        )
        proc = run_bash(RUN_ALL, args, env=env)
        return GateRun(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            out_path=out_path,
            report=read_json_object(out_path),
        )

    return run
