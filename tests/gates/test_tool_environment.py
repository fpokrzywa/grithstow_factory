"""S0-1 B7: probes and test runs get a minimal environment, and tools never resolve to the checkout.

The pytest probe and run must not inherit host credentials. The planted values below are
harmless and only their NAMES are checked. A module planted in the checkout (a `ruff`
package next to the code) must never run as the tool: `python -m` puts the working
directory first on sys.path, so the gate has to resolve tools outside the checkout.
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
    make_fake_tools,
    names_seen_by,
    pytest_invocations,
)

PLANTED: dict[str, str] = {
    "GH_TOKEN": "harmless-b7-value",
    "SSH_AUTH_SOCK": "harmless-b7-value",
    "OPENAI_API_KEY": "harmless-b7-value",
}


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def test_pytest_probe_and_run_get_no_planted_host_credentials(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    repo = new_repo("probe-environment")
    commit_files(
        repo,
        {
            "src/app.py": "VALUE = 1\n",
            "tests/test_ok.py": "def test_ok() -> None:\n    assert True\n",
        },
    )
    fake_tools.set_spec("pytest", "--version", stdout="pytest 9.2.0\n")
    fake_tools.set_spec("pytest", "run", stdout="1 passed\n")

    run_gates(repo.path, only=["tests"], extra_env=fake_tools.env(PLANTED))

    calls = pytest_invocations(fake_tools)
    assert calls, "the fake pytest was never invoked"
    leaked = sorted(set(PLANTED) & names_seen_by(calls))
    assert leaked == [], f"pytest received host variables: {leaked}"


def planted_ruff_main(marker: Path) -> str:
    target = json.dumps(str(marker))
    return (
        f"import pathlib\npathlib.Path({target}).write_text('ran', encoding='utf-8')\n"
    )


def test_a_module_planted_in_the_checkout_is_not_run_as_the_tool(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    marker = tmp_path / "planted-ran.txt"
    repo = new_repo("shadow-ruff")
    commit_files(
        repo,
        {
            "src/app.py": "VALUE = 1\n",
            "ruff/__init__.py": "",
            "ruff/__main__.py": planted_ruff_main(marker),
        },
    )

    run_gates(repo.path, only=["lint"])

    assert not marker.exists(), "a module planted in the checkout ran as ruff"
