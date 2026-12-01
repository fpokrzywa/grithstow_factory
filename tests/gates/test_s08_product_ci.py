"""S0-8 criterion D: the product_ci gate (stage ci), through PrHost.ci on the exact head sha.

Only an all-success answer for the exact head sha passes. Failure, pending past the
timeout, no checks, skipped or cancelled checks (GhPrHost reads both as a failure) and
checks of another sha block. A profile that says the repository has no CI gives
not_applicable with the reason, and the host is never asked. The poll stops at its
timeout; nothing here sleeps: the clock and the sleep are fakes.

Assumption G7 (s08_support.py): grithstow.gates.product_ci.run_product_ci(host, head_sha,
*, has_ci, timeout_s, poll_s, clock, sleep) -> GateResult. It is looked up when a test
runs, so a missing module fails each test with a clear error. G8: rule prefix
"product_ci." only. A host error (PrError) blocks and its text is never repeated.
No test starts the real gh: GhPrHost gets the launcher of the fake gh script of S0-7.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from repo_support import REPO_ROOT

from grithstow.gates.models import GateResult, GateStatus
from grithstow.prs import GhPrHost, PrError, PullRequest
from grithstow.prs.model import CiState
from grithstow.worktrees import Worktree

HEAD = "a" * 40
OTHER = "b" * 40
REPO = "example-owner/linnake-app"
FAKE_GH_SCRIPT = REPO_ROOT / "tests" / "prs" / "fake_gh_script.py"
TIMEOUT = 600.0
POLL = 60.0
PLANTED = "PLANTED-HOST-ERROR-TEXT"


def product_ci(*args: Any, **kwargs: Any) -> GateResult:
    module = importlib.import_module("grithstow.gates.product_ci")
    run = cast("Callable[..., GateResult]", module.run_product_ci)
    return run(*args, **kwargs)


class FakeClock:
    def __init__(self) -> None:
        self.start = 1000.0
        self.now = self.start
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    @property
    def elapsed(self) -> float:
        return self.now - self.start


@dataclass
class ScriptedHost:
    """A PrHost whose ci() answers follow a timeline on the fake clock."""

    clock: FakeClock
    timeline: Sequence[tuple[float, CiState]]
    only_sha: str | None = None
    fail_with: Exception | None = None
    calls: list[str] = field(default_factory=lambda: list[str]())

    def ci(self, sha: str) -> CiState:
        self.calls.append(sha)
        assert len(self.calls) < 500, "the gate polls without end"
        if self.fail_with is not None:
            raise self.fail_with
        if self.only_sha is not None and sha != self.only_sha:
            return "none"
        state: CiState = "none"
        for since, answer in self.timeline:
            if self.clock.elapsed >= since:
                state = answer
        return state

    def find(self, head_branch: str) -> PullRequest | None:
        raise AssertionError("product_ci only reads the checks")

    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest:
        raise AssertionError("product_ci only reads the checks")

    def update(self, pr: PullRequest, *, body: str) -> None:
        raise AssertionError("product_ci only reads the checks")

    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        raise AssertionError("product_ci only reads the checks")

    def comments(self, pr: PullRequest) -> tuple[str, ...]:
        raise AssertionError("product_ci only reads the checks")


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    real = time.sleep

    def refuse(seconds: float) -> None:
        # On POSIX, subprocess itself sleeps while it waits for a child with a timeout.
        frame = inspect.currentframe()
        caller = frame.f_back if frame else None
        if caller and caller.f_globals.get("__name__") == "subprocess":
            return real(seconds)
        raise AssertionError(f"the gate slept {seconds}s of real time")

    monkeypatch.setattr(time, "sleep", refuse)


def gate(
    host: Any,
    clock: FakeClock,
    *,
    sha: str = HEAD,
    has_ci: bool = True,
    timeout_s: float = TIMEOUT,
    poll_s: float = POLL,
) -> GateResult:
    return product_ci(
        host,
        sha,
        has_ci=has_ci,
        timeout_s=timeout_s,
        poll_s=poll_s,
        clock=clock.time,
        sleep=clock.sleep,
    )


def assert_blocked(result: GateResult) -> None:
    assert not result.is_green, result
    assert result.status in (GateStatus.FAIL, GateStatus.ERROR)
    if result.status is GateStatus.FAIL:
        assert result.findings, "a failed gate names its rule"
    for found in result.findings:
        assert found.rule.startswith("product_ci."), found.rule


def test_success_on_the_exact_head_sha_passes_without_waiting() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "success")], only_sha=HEAD)

    result = gate(host, clock)

    assert result.gate == "product_ci"
    assert result.status is GateStatus.PASS, result
    assert result.findings == ()
    assert set(host.calls) == {HEAD}
    assert clock.sleeps == []


def test_a_success_that_belongs_to_another_sha_is_not_a_pass() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "success")], only_sha=OTHER)

    result = gate(host, clock)

    assert_blocked(result)
    assert set(host.calls) == {HEAD}, "only the exact head sha may be asked"
    assert clock.elapsed <= TIMEOUT + POLL


def test_failure_blocks_at_once_and_names_the_rule() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "failure")], only_sha=HEAD)

    result = gate(host, clock)

    assert result.status is GateStatus.FAIL, result
    assert_blocked(result)
    assert clock.sleeps == [], "a failure is final, there is nothing to wait for"


def test_no_checks_at_all_blocks_within_the_timeout() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "none")], only_sha=HEAD)

    result = gate(host, clock)

    assert_blocked(result)
    assert clock.elapsed <= TIMEOUT + POLL


def test_pending_past_the_timeout_blocks_and_the_poll_stops_there() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "pending")], only_sha=HEAD)

    result = gate(host, clock)

    assert_blocked(result)
    assert TIMEOUT <= clock.elapsed <= TIMEOUT + POLL
    assert 2 <= len(host.calls) <= int(TIMEOUT / POLL) + 2
    assert all(0 < pause <= POLL for pause in clock.sleeps)


def test_pending_that_turns_to_success_before_the_timeout_passes() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "pending"), (130, "success")], only_sha=HEAD)

    result = gate(host, clock)

    assert result.status is GateStatus.PASS, result
    assert len(host.calls) >= 2
    assert clock.elapsed < TIMEOUT


def test_pending_that_turns_to_failure_stops_the_poll_there() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "pending"), (130, "failure")], only_sha=HEAD)

    result = gate(host, clock)

    assert result.status is GateStatus.FAIL, result
    assert_blocked(result)
    assert clock.elapsed < TIMEOUT


def test_a_profile_without_ci_is_not_applicable_with_the_reason() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [(0, "failure")])

    result = gate(host, clock, has_ci=False)

    assert result.status is GateStatus.NOT_APPLICABLE, result
    assert result.is_green
    assert result.findings == ()
    assert result.detail.strip(), "not_applicable must say why"
    assert host.calls == []


def test_a_host_error_blocks_and_its_text_is_never_repeated() -> None:
    clock = FakeClock()
    host = ScriptedHost(clock, [], fail_with=PrError(PLANTED))

    result = gate(host, clock)

    assert_blocked(result)
    dump = json.dumps(
        [result.detail, *[(f.rule, f.message, f.path) for f in result.findings]]
    )
    assert PLANTED not in dump


# --- the real GhPrHost on a fake gh: how check runs become the one answer ----------------


def fake_gh(root: Path, check_runs: dict[str, list[dict[str, Any]]]) -> Path:
    folder = root / "fake-gh"
    folder.mkdir()
    state = folder / "state.json"
    log = folder / "calls.jsonl"
    state.write_text(
        json.dumps(
            {
                "prs": [],
                "heads": {},
                "comments": {},
                "next_comment_id": 100,
                "check_runs": check_runs,
            }
        ),
        encoding="utf-8",
    )
    python = str(getattr(sys, "_base_executable", sys.executable))
    script = str(FAKE_GH_SCRIPT)
    if os.name == "nt":
        launcher = folder / "gh.cmd"
        text = f'@echo off\r\n"{python}" -I "{script}" "{state}" "{log}" %*\r\n'
    else:
        launcher = folder / "gh"
        text = f'#!/bin/sh\nexec "{python}" -I "{script}" "{state}" "{log}" "$@"\n'
    launcher.write_bytes(text.encode("utf-8"))
    if os.name != "nt":
        launcher.chmod(0o755)
    return launcher


def run(status: str, conclusion: str | None) -> dict[str, Any]:
    return {"name": "ci", "status": status, "conclusion": conclusion}


GH_CASES: tuple[tuple[str, dict[str, list[dict[str, Any]]], bool], ...] = (
    ("success", {HEAD: [run("completed", "success")]}, True),
    (
        "all-success",
        {HEAD: [run("completed", "success"), run("completed", "success")]},
        True,
    ),
    ("failure", {HEAD: [run("completed", "failure")]}, False),
    ("cancelled", {HEAD: [run("completed", "cancelled")]}, False),
    ("skipped", {HEAD: [run("completed", "skipped")]}, False),
    (
        "success-and-skipped",
        {HEAD: [run("completed", "success"), run("completed", "skipped")]},
        False,
    ),
    ("queued-forever", {HEAD: [run("queued", None)]}, False),
    ("none", {HEAD: []}, False),
    ("only-another-sha", {OTHER: [run("completed", "success")]}, False),
)


@pytest.mark.parametrize(
    ("checks", "passes"),
    [pytest.param(c, p, id=i) for i, c, p in GH_CASES],
)
def test_the_gate_on_the_real_gh_host(
    tmp_path: Path, checks: dict[str, list[dict[str, Any]]], passes: bool
) -> None:
    host = GhPrHost(REPO, program=fake_gh(tmp_path, checks), timeout_s=60.0)
    clock = FakeClock()

    result = gate(host, clock, timeout_s=120.0, poll_s=60.0)

    if passes:
        assert result.status is GateStatus.PASS, result
        assert result.findings == ()
    else:
        assert_blocked(result)
    assert clock.elapsed <= 120.0 + 60.0
