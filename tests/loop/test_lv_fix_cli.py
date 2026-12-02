"""LV-fix acceptance: product projects at the command line (AC1, AC2, AC3, AC6).

`grithstow.__main__.main` and `_run` run in this process on a scratch factory root. The
agents, the reviewer and the gates are fakes, the product is a scratch git repository, no
test starts claude, codex or gh, and none uses the network (see lv_fix_kit.py, K1-K4).
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from lv_fix_kit import (
    BASE,
    FACTORY_GATE,
    FACTORY_KEY,
    LINNAKE_GATE,
    PRODUCT,
    SECRET_SHAPED_TOKEN,
    AgentLog,
    GateSpy,
    Product,
    QuietWorktrees,
    ReviewerSpy,
    agent_factory,
    isolate_git,
    job_history,
    make_factory_root,
    make_product,
    write_ticket_folder,
)

import grithstow.agents as agents_module
import grithstow.prs.story as story_module
from grithstow.agents import Vendor
from grithstow.jobs import State
from grithstow.prs import LocalPrHost

entry: ModuleType = importlib.import_module("grithstow.__main__")

GATE_NAME = {
    FACTORY_KEY: FACTORY_GATE,
    "linnake": LINNAKE_GATE,
    PRODUCT: f"local/{PRODUCT}",
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.product = make_product(tmp_path / "product")
        self.tickets = write_ticket_folder(tmp_path)
        self.factory = make_factory_root(
            tmp_path,
            {
                FACTORY_KEY: (self.product.repo, FACTORY_GATE),
                "linnake": (self.product.repo, LINNAKE_GATE),
                PRODUCT: (self.product.repo, None),
            },
            self.product.work_root,
        )
        self.state = self.product.state_dir


def patch_entry(monkeypatch: pytest.MonkeyPatch, setup: Setup) -> None:
    monkeypatch.setattr(
        entry, "__file__", str(setup.factory / "src" / "grithstow" / "__main__.py")
    )
    monkeypatch.setattr(entry, "GitWorktrees", QuietWorktrees)


def main_with(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: Setup,
    *args: str,
) -> tuple[int, str]:
    patch_entry(monkeypatch, setup)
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


class Spied:
    """Everything the CLI would start, replaced by recorders."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.loops: list[dict[str, Any]] = []
        self.runners: list[str] = []
        self.github: list[str] = []
        self.gates = GateSpy()
        spied = self

        class StubLoop:
            def __init__(self, **wiring: Any) -> None:
                spied.loops.append(wiring)

            def run(self) -> None:
                return None

        def runner(name: str) -> Callable[..., object]:
            def build(*_args: object, **_kwargs: object) -> object:
                spied.runners.append(name)
                return object()

            return build

        class StubGitHub:
            def __init__(self, repo: str) -> None:
                spied.github.append(repo)

            def story_head(self, wt: object) -> str | None:
                return None

        monkeypatch.setattr(entry, "RunLoop", StubLoop)
        monkeypatch.setattr(entry, "ClaudeRunner", runner("claude"))
        monkeypatch.setattr(agents_module, "CodexRunner", runner("codex"))
        monkeypatch.setattr(entry, "_GitHubHost", StubGitHub)
        monkeypatch.setattr(entry, "_ReviewHost", StubGitHub)
        monkeypatch.setattr(entry, "run_gates", self.gates)

    def gate_project_of_the_loop(self, tmp_path: Path) -> str:
        assert len(self.loops) == 1, "the loop was not built"
        self.gates.projects.clear()
        self.loops[0]["gates"].run(
            tmp_path, base_sha="0" * 40, story_id="DUM-1", stage="local"
        )
        assert len(self.gates.projects) == 1
        return self.gates.projects[0]


# ---- AC1: every project key in config/factory.yaml is accepted ------------------


@pytest.mark.parametrize("key", [FACTORY_KEY, "linnake", PRODUCT])
def test_ac1_every_configured_project_key_is_accepted_with_pr_local(
    key: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)
    spied = Spied(monkeypatch)

    code, err = main_with(monkeypatch, capsys, setup, "--project", key, "--pr-local")

    assert code == 0, err
    assert len(spied.loops) == 1
    assert spied.loops[0]["project"] == key


@pytest.mark.parametrize("key", ["linnake", PRODUCT])
def test_ac1_a_product_project_without_pr_local_is_refused_before_any_agent(
    key: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)
    spied = Spied(monkeypatch)

    code, err = main_with(monkeypatch, capsys, setup, "--project", key)

    assert code == 1
    assert "--pr-local" in err
    assert spied.runners == []
    assert spied.loops == []
    assert spied.github == []


def test_ac1_the_factory_project_still_runs_without_pr_local(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)
    spied = Spied(monkeypatch)

    code, err = main_with(monkeypatch, capsys, setup, "--project", FACTORY_KEY)

    assert code == 0, err
    assert FACTORY_GATE in spied.github
    assert len(spied.loops) == 1


def test_ac1_a_key_that_is_not_configured_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)
    spied = Spied(monkeypatch)

    try:
        code, _err = main_with(
            monkeypatch, capsys, setup, "--project", "nonesuch", "--pr-local"
        )
    except SystemExit as exc:
        code = 2 if exc.code is None else int(str(exc.code))

    assert code != 0
    assert spied.runners == []
    assert spied.loops == []


# ---- AC2: one gate project name per project ----------------------------------------


@pytest.mark.parametrize("key", [FACTORY_KEY, "linnake", PRODUCT])
def test_ac2_the_loop_gates_run_under_the_projects_gate_name(
    key: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)
    spied = Spied(monkeypatch)

    code, err = main_with(monkeypatch, capsys, setup, "--project", key, "--pr-local")

    assert code == 0, err
    assert spied.gate_project_of_the_loop(tmp_path) == GATE_NAME[key]


# ---- AC3: one ticket of a product with no GitHub repo, end to end --------------------


def run_product_once(
    product: Product,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str, AgentLog, GateSpy]:
    log = AgentLog(transcripts=product.root / "transcripts")
    gates = GateSpy()
    patch_entry(monkeypatch, setup)
    monkeypatch.setattr(entry, "ClaudeRunner", agent_factory(Vendor.CLAUDE, log))
    monkeypatch.setattr(agents_module, "CodexRunner", agent_factory(Vendor.CODEX, log))
    monkeypatch.setattr(entry, "CrossVendorReviewer", ReviewerSpy)
    monkeypatch.setattr(entry, "run_gates", gates)
    # publish reads the boundary profile of the project from the factory config
    monkeypatch.setattr(story_module, "default_factory_root", lambda: setup.factory)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "grithstow",
            "--project",
            PRODUCT,
            "--pr-local",
            "--state-dir",
            str(setup.state),
            "--tickets",
            str(setup.tickets),
        ],
    )
    code = int(entry.main())
    return code, capsys.readouterr().err, log, gates


def test_ac3_one_invocation_takes_one_ticket_to_the_queue_with_one_pr_and_one_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)

    code, err, log, gates = run_product_once(setup.product, setup, monkeypatch, capsys)

    history = job_history(setup.product, "DUM-1")
    states = [(r.state.value, r.reason) for r in history]
    assert code == 0, err
    assert history, "the story has no job"
    assert history[-1].state is State.IN_QUEUE, states
    assert not [r for r in history if r.state is State.BLOCKED], states
    assert set(gates.projects) == {f"local/{PRODUCT}"}
    builders = log.vendors_for("builder")
    assert len(builders) == 1
    assert history[-1].built_by == tuple(sorted(builders))

    prs_dir = setup.state / PRODUCT / "prs"
    assert len(list(prs_dir.glob("*.json"))) == 1
    host = LocalPrHost(prs_dir)
    pr = host.find("story/DUM-1")
    assert pr is not None
    assert history[-1].pr == pr.ref
    verdicts = [c for c in host.comments(pr) if c.startswith("grithstow:verdict:")]
    assert len(verdicts) == 1, verdicts
    (builder,) = builders
    reviewer = "claude" if builder == "codex" else "codex"
    assert verdicts[0].startswith(f"grithstow:verdict:{reviewer}:{pr.head_sha}")
    assert pr.base_branch == BASE


# ---- AC6: an unexpected failure names its class and keeps its message redacted -------


class ExoticError(Exception):
    pass


FAILURES: list[tuple[str, Callable[[str], Exception]]] = [
    ("RuntimeError", RuntimeError),
    ("ExoticError", ExoticError),
    ("KeyError", KeyError),
]


@pytest.mark.parametrize(("name", "make"), FAILURES, ids=[case[0] for case in FAILURES])
def test_ac6_an_unexpected_exception_returns_1_and_names_its_class_only(
    name: str,
    make: Callable[[str], Exception],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)

    def explode(*_args: object, **_kwargs: object) -> None:
        raise make(f"could not use {SECRET_SHAPED_TOKEN} for the run")

    monkeypatch.setattr(entry, "_run", explode)

    code, err = main_with(monkeypatch, capsys, setup, "--project", FACTORY_KEY)

    assert code == 1
    assert SECRET_SHAPED_TOKEN not in err
    assert "Zq9Zq9" not in err
    lines = err.splitlines()
    first = next(
        (
            i
            for i, line in enumerate(lines)
            if "Could not run Grithstow safely." in line
        ),
        None,
    )
    assert first is not None, err
    following = lines[first + 1] if first + 1 < len(lines) else ""
    assert name in lines[first] or name in following, err


def test_ac6_a_configuration_error_still_prints_its_own_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = Setup(tmp_path)
    loop_error = importlib.import_module("grithstow.loop").LoopConfigError

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise loop_error("The state directory must be outside Git checkouts.")

    monkeypatch.setattr(entry, "_run", refuse)

    code, err = main_with(monkeypatch, capsys, setup, "--project", FACTORY_KEY)

    assert code == 1
    assert "The state directory must be outside Git checkouts." in err
    assert "Could not run Grithstow safely." not in err
