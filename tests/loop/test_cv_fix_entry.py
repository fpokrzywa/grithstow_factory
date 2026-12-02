"""CV-fix B: the command line entry point's refusals, waiting loop and small helpers.

`grithstow.__main__` runs in this process on a scratch factory root. The loop, the
runners and the gates are fakes, the product is a scratch git repository, no test starts
claude, codex or gh, and none uses the network (see lv_fix_kit.py).
"""

from __future__ import annotations

import argparse
import importlib
import runpy
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from lv_fix_kit import (
    FACTORY_GATE,
    FACTORY_KEY,
    GateSpy,
    QuietWorktrees,
    isolate_git,
    make_factory_root,
    make_product,
    write_ticket_folder,
)

import grithstow.agents as agents_module
from grithstow.agents import AgentSpec, RunResult, RunStatus, Vendor
from grithstow.jobs import State
from grithstow.prs import LocalPrHost, PullRequest
from grithstow.worktrees import Worktree
from grithstow.worktrees.config import PROJECT_REMOTES

entry: ModuleType = importlib.import_module("grithstow.__main__")

PR = PullRequest(
    ref="https://forge.invalid/owner/repo/pull/1",
    head_branch="story/X-1",
    base_branch="main",
    head_sha="a" * 40,
    draft=True,
    state="open",
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


class Setup:
    def __init__(
        self, tmp_path: Path, projects: Mapping[str, str | None] | None = None
    ) -> None:
        self.product = make_product(tmp_path / "product")
        self.tickets = write_ticket_folder(tmp_path)
        wanted = {FACTORY_KEY: FACTORY_GATE} if projects is None else projects
        self.factory = make_factory_root(
            tmp_path,
            {key: (self.product.repo, github) for key, github in wanted.items()},
            self.product.work_root,
        )
        self.state = self.product.state_dir


class Spied:
    """Everything the CLI would start, replaced by recorders."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.loop_runs = 0
        self.sleeps: list[float] = []
        self.gates = GateSpy()
        spied = self

        class StubLoop:
            def __init__(self, **wiring: Any) -> None:
                pass

            def run(self) -> None:
                spied.loop_runs += 1

        def runner(*_args: object, **_kwargs: object) -> object:
            return object()

        class StubGitHub:
            def __init__(self, repo: str) -> None:
                pass

            def story_head(self, wt: object) -> str | None:
                return None

        monkeypatch.setattr(entry, "RunLoop", StubLoop)
        monkeypatch.setattr(entry, "ClaudeRunner", runner)
        monkeypatch.setattr(agents_module, "CodexRunner", runner)
        monkeypatch.setattr(entry, "_GitHubHost", StubGitHub)
        monkeypatch.setattr(entry, "_ReviewHost", StubGitHub)
        monkeypatch.setattr(entry, "run_gates", self.gates)
        monkeypatch.setattr(entry.time, "sleep", self.sleeps.append)


def main_with(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: Setup,
    *args: str,
) -> tuple[int, str]:
    monkeypatch.setattr(
        entry, "__file__", str(setup.factory / "src" / "grithstow" / "__main__.py")
    )
    monkeypatch.setattr(entry, "GitWorktrees", QuietWorktrees)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "grithstow",
            "--state-dir",
            str(setup.state),
            "--tickets",
            str(setup.tickets),
            *args,
        ],
    )
    code = entry.main()
    return int(code), capsys.readouterr().err


# ------------------------------------------------------------------- the helpers


def test_a_usage_fraction_inside_zero_and_one_is_accepted() -> None:
    assert entry._fraction("0") == 0.0
    assert entry._fraction("0.25") == 0.25
    assert entry._fraction("1") == 1.0


@pytest.mark.parametrize("value", ["1.5", "-0.1"])
def test_a_usage_fraction_outside_zero_and_one_is_refused(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="between 0 and 1"):
        entry._fraction(value)


def test_the_local_review_host_leaves_review_comments_to_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[tuple[str, str]] = []

    def comment(self: LocalPrHost, pr: PullRequest, marker: str, body: str) -> None:
        posted.append((marker, body))

    monkeypatch.setattr(LocalPrHost, "comment", comment)
    folder = tmp_path / "prs"
    folder.mkdir()
    host = entry._LocalReviewHost(folder)

    host.comment(PR, "<!-- grithstow:review:abc -->", "verdict")
    host.comment(PR, "<!-- status -->", "status")

    assert posted == [("<!-- status -->", "status")]


def make_result(spec: AgentSpec, worktree: Worktree, status: RunStatus) -> RunResult:
    return RunResult(
        schema_version=1,
        status=status,
        spec=spec,
        story_id=worktree.story_id,
        base_sha=worktree.base_sha,
        head_sha=worktree.base_sha,
        commits=(),
        changed_paths=(),
        violations=(),
        final_message="",
        transcript=worktree.path / "t.jsonl",
        transcript_sha256="0" * 64,
        exit_code=None,
        started_at="2026-12-02T10:00:00Z",
        minutes=0.0,
        tokens_in=None,
        tokens_out=None,
        error=None,
    )


class FixedRunner:
    def __init__(self, status: RunStatus) -> None:
        self.status = status
        self.calls: list[str] = []

    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult:
        self.calls.append(prompt)
        return make_result(agent, worktree, self.status)


def review_spec(vendor: Vendor) -> AgentSpec:
    return AgentSpec(
        vendor=vendor,
        role="reviewer",
        tier="T3",
        model="m",
        effort=None,
        timeout_s=60,
        mode="read_only",
        attempt=1,
    )


@pytest.mark.parametrize(
    ("status", "paused"),
    [
        (RunStatus.RATE_LIMITED, {Vendor.CODEX}),
        (RunStatus.OK, set[Vendor]()),
        (RunStatus.TIMEOUT, set[Vendor]()),
    ],
)
def test_the_review_runner_pauses_a_vendor_only_when_it_is_rate_limited(
    tmp_path: Path, status: RunStatus, paused: set[Vendor]
) -> None:
    worktree = Worktree(
        project="p",
        story_id="X-1",
        path=tmp_path,
        branch="story/X-1",
        base_ref="main",
        base_sha="0" * 40,
        touches=(),
    )
    inner = FixedRunner(status)
    seen: set[Vendor] = set()
    runner = entry._ReviewRunner(inner, seen)

    result = runner.run(review_spec(Vendor.CODEX), worktree, "review it")

    assert result.status == status
    assert inner.calls == ["review it"]
    assert seen == paused


# ---------------------------------------------------------------- refusals


def test_a_state_directory_inside_a_checkout_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Spied(monkeypatch)
    setup = Setup(tmp_path)
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    setup.state = checkout / "state"
    setup.state.mkdir()

    code, err = main_with(monkeypatch, capsys, setup)

    assert code == 1
    assert "must be outside Git checkouts" in err


def test_a_missing_codex_adapter_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Spied(monkeypatch)
    monkeypatch.delattr(agents_module, "CodexRunner", raising=False)

    code, err = main_with(monkeypatch, capsys, Setup(tmp_path))

    assert code == 1
    assert "Codex adapter is unavailable" in err


def test_an_invalid_phase_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spied = Spied(monkeypatch)

    code, err = main_with(monkeypatch, capsys, Setup(tmp_path), "--phase", "X1")

    assert code == 1
    assert "Invalid phase name" in err
    assert spied.loop_runs == 0


def test_a_project_without_a_github_repository_is_refused_for_remote_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spied = Spied(monkeypatch)
    monkeypatch.delitem(PROJECT_REMOTES, FACTORY_KEY)
    setup = Setup(tmp_path, {FACTORY_KEY: None})

    code, err = main_with(monkeypatch, capsys, setup)

    assert code == 1
    assert "no approved GitHub repository" in err
    assert spied.loop_runs == 0


def test_a_missing_state_directory_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["grithstow", "--tickets", str(tmp_path)])

    with pytest.raises(SystemExit) as caught:
        entry.main()

    assert caught.value.code == 2
    assert "GRITHSTOW_STATE is required" in capsys.readouterr().err


def test_running_the_module_as_a_script_exits_with_the_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["grithstow", "--tickets", str(tmp_path)])

    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(entry.__file__), run_name="__main__")

    assert caught.value.code == 2
    assert "GRITHSTOW_STATE is required" in capsys.readouterr().err


# ------------------------------------------------------------ waiting for CI


class StoreLog:
    """What one test's fake store saw; owned by that test alone."""

    def __init__(self, waits: int) -> None:
        self.waits = waits
        self.opened: list[tuple[Path, str]] = []


def store_class(log: StoreLog) -> type:
    """A job store whose unfinished jobs wait for CI on the first calls."""

    class FakeStore:
        def __init__(self, state: Path, project: str) -> None:
            log.opened.append((state, project))

        def __enter__(self) -> FakeStore:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def unfinished(self) -> list[SimpleNamespace]:
            if log.waits > 0:
                log.waits -= 1
                return [SimpleNamespace(state=State.AWAITING_CI)]
            return [SimpleNamespace(state=State.BLOCKED)]

    return FakeStore


def test_a_remote_run_waits_for_ci_and_runs_the_loop_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spied = Spied(monkeypatch)
    log = StoreLog(waits=2)
    monkeypatch.setattr(entry, "FileJobStore", store_class(log))
    setup = Setup(tmp_path)

    code, err = main_with(monkeypatch, capsys, setup)

    assert (code, err) == (0, "")
    assert spied.sleeps == [15, 15]
    assert spied.loop_runs == 3
    assert log.opened == [(setup.state.resolve(), FACTORY_KEY)]


def test_a_local_run_never_waits_for_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spied = Spied(monkeypatch)
    log = StoreLog(waits=5)
    monkeypatch.setattr(entry, "FileJobStore", store_class(log))

    code, err = main_with(monkeypatch, capsys, Setup(tmp_path), "--pr-local")

    assert (code, err) == (0, "")
    assert spied.sleeps == []
    assert spied.loop_runs == 1
    assert log.waits == 5
