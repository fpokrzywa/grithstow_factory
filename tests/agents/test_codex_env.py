"""S0-6 acceptance: the Codex child gets only what the factory allows of CODEX_HOME.

CODEX_HOME passes through only when it is an absolute path outside the worktree. A
relative or in-worktree value is dropped (or the run is refused). OPENAI_API_KEY and
CODEX_API_KEY refuse the run before anything starts. No token variable reaches the child.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import cast

import pytest
from agent_support import Harness, base_env, result_step, write_step
from codex_support import (
    CODEX,
    PROMPT6,
    STORY6,
    assert_nothing_ran,
    execute,
    make_runner,
    spec_for,
)

from grithstow.agents import AgentError


def child_env(h: Harness) -> dict[str, str]:
    calls = h.calls()
    assert len(calls) == 1, f"expected one child call, saw {len(calls)}"
    return cast(dict[str, str], calls[0]["env"])


def env_without_codex_home() -> dict[str, str]:
    env = base_env()
    env.pop("CODEX_HOME", None)
    return env


def env_with(key: str, value: str) -> dict[str, str]:
    env = env_without_codex_home()
    env[key] = value
    return env


@pytest.mark.parametrize("key", ["OPENAI_API_KEY", "CODEX_API_KEY"])
def test_openai_or_codex_api_key_refuses_the_run(harness: Harness, key: str) -> None:
    value = "canary-" + secrets.token_hex(12)
    wt = harness.worktree(STORY6)
    harness.set_plan([result_step("should not run")])

    with pytest.raises(AgentError) as info:
        make_runner(CODEX, harness, env=env_with(key, value)).run(
            spec_for(CODEX), wt, PROMPT6
        )

    assert value not in str(info.value)
    assert_nothing_ran(harness, wt.base_sha)


def test_absolute_codex_home_outside_the_worktree_passes_through(
    harness: Harness,
) -> None:
    home = harness.root / "codex-home"
    home.mkdir()
    env = env_without_codex_home()
    env["CODEX_HOME"] = str(home)

    execute(harness, CODEX, [result_step("ok")], env=env)

    passed = child_env(harness).get("CODEX_HOME")
    assert passed is not None, "CODEX_HOME was not passed through"
    assert Path(passed).resolve() == home.resolve()


@pytest.mark.parametrize("kind", ["relative", "inside-worktree"])
def test_codex_home_is_dropped_unless_absolute_and_outside_the_worktree(
    harness: Harness, kind: str
) -> None:
    wt = harness.worktree(STORY6)
    value = "codex-home" if kind == "relative" else str(wt.path / "codex-home")
    env = env_without_codex_home()
    env["CODEX_HOME"] = value
    harness.set_plan([result_step("ok")])

    refused = False
    try:
        make_runner(CODEX, harness, env=env).run(spec_for(CODEX), wt, PROMPT6)
    except AgentError:
        refused = True

    if refused:
        assert harness.calls() == [], "a refused run must not start the child"
    else:
        assert "CODEX_HOME" not in child_env(harness)


def test_codex_home_is_absent_when_the_parent_does_not_set_it(harness: Harness) -> None:
    execute(harness, CODEX, [result_step("ok")], env=env_without_codex_home())

    assert "CODEX_HOME" not in child_env(harness)


def test_no_token_or_openai_or_codex_variable_reaches_the_child(
    harness: Harness,
) -> None:
    canaries = {
        "GITHUB_TOKEN": "canary-" + secrets.token_hex(8),
        "CODEX_ACCESS_TOKEN": "canary-" + secrets.token_hex(8),
        "OPENAI_SESSION_TOKEN": "canary-" + secrets.token_hex(8),
        "FIXTURE_SERVICE_TOKEN": "canary-" + secrets.token_hex(8),
    }
    env = env_without_codex_home()
    env.update(canaries)
    wt = harness.worktree(STORY6)

    execute(
        harness,
        CODEX,
        [write_step("src/app/feature.py", "x = 1\n"), result_step("ok")],
        env=env,
    )

    seen = child_env(harness)
    for name, value in canaries.items():
        assert name not in seen
        assert value not in seen.values()
    assert not [name for name in seen if name.upper().startswith(("CODEX_", "OPENAI_"))]
    assert Path(seen["TEMP"]).resolve() == (wt.path / ".tmp").resolve()
    assert Path(seen["TMP"]).resolve() == (wt.path / ".tmp").resolve()
