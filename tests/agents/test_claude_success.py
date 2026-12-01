"""S0-5 acceptance: a run's edits land as one commit on the story branch, with a transcript.

Also the contract for what the child is given: the prompt on stdin only, a fixed argv
with no bypass, push or network tool, and an allow-list environment.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from pathlib import Path
from typing import cast

from agent_support import (
    CLOCK_NOW,
    MODEL,
    PROMPT,
    STORY,
    TOOL_TOKENS_FORBIDDEN,
    Harness,
    agent_spec,
    argv_of,
    base_env,
    branch_head,
    commit_files,
    commit_trailers,
    git,
    result_step,
    run_story,
    say,
    sha256_file,
    value_after,
    write_step,
)

from grithstow.agents import RunStatus


def test_success_lands_one_commit_on_the_story_branch(harness: Harness) -> None:
    wt = harness.worktree()
    harness.set_plan(
        [
            write_step("src/app/feature.py", "def feature():\n    return 1\n"),
            write_step("docs/notes.md", "notes\n"),
            say("editing the feature"),
            result_step("done with the feature", input_tokens=812, output_tokens=143),
        ]
    )
    result = harness.runner().run(agent_spec(), wt, PROMPT)

    repo = harness.repo
    head = branch_head(repo, f"story/{STORY}")
    assert result.status is RunStatus.OK
    assert result.error is None
    assert result.violations == ()
    assert result.exit_code == 0
    assert result.base_sha == wt.base_sha
    assert result.head_sha == head
    assert result.commits == (head,)
    assert sorted(result.changed_paths) == ["docs/notes.md", "src/app/feature.py"]

    assert git(repo, "rev-list", "--count", f"{wt.base_sha}..{head}") == "1"
    assert commit_files(repo, head) == ["docs/notes.md", "src/app/feature.py"]
    assert git(wt.path, "rev-parse", "HEAD") == head

    trailers = commit_trailers(repo, head)
    assert f"Story: {STORY}" in trailers
    assert f"Built-By: claude/{MODEL}" in trailers
    assert "Attempt: 1" in trailers


def test_success_reports_fake_output_and_stores_the_transcript(
    harness: Harness,
) -> None:
    result = run_story(
        harness,
        [
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done with the feature", input_tokens=812, output_tokens=143),
        ],
    )

    assert result.final_message == "done with the feature"
    assert result.tokens_in == 812
    assert result.tokens_out == 143
    assert result.minutes >= 0
    assert datetime.fromisoformat(result.started_at) == CLOCK_NOW

    expected = harness.state_dir / "transcripts" / STORY / "1-builder.jsonl"
    assert Path(result.transcript).resolve() == expected.resolve()
    assert expected.is_file()
    assert result.transcript_sha256 == sha256_file(expected)
    assert "done with the feature" in expected.read_text(encoding="utf-8")


def test_missing_usage_is_none_not_zero(harness: Harness) -> None:
    result = run_story(
        harness,
        [write_step("src/app/feature.py", "x = 1\n"), result_step("ok", usage=False)],
    )

    assert result.status is RunStatus.OK
    assert result.tokens_in is None
    assert result.tokens_out is None


def test_droppings_are_never_staged(harness: Harness) -> None:
    result = run_story(
        harness,
        [
            write_step(".remember/notes.md", "memory\n"),
            write_step(".claude/memo.json", "{}\n"),
            write_step(".tmp/scratch.txt", "scratch\n"),
            write_step(".venv/marker.txt", "venv\n"),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.changed_paths == ("src/app/feature.py",)
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]


def test_prompt_is_on_stdin_and_argv_is_fixed(harness: Harness) -> None:
    run_story(harness, [result_step("first")])
    run_story(harness, [result_step("second")], attempt=2)
    first, second = harness.calls()

    argv = argv_of(first)
    assert PROMPT in str(first["stdin"])
    assert all(PROMPT not in arg for arg in argv)
    assert "-p" in argv
    assert value_after(argv, "--model") == MODEL

    flag = "--allowedTools" if "--allowedTools" in argv else "--tools"
    tools = value_after(argv, flag)
    assert tools.strip()
    for token in TOOL_TOKENS_FORBIDDEN:
        assert token not in tools.lower(), f"{token} in the tool list"
    assert not any("bypass" in arg.lower() for arg in argv)
    assert not any("dangerously" in arg.lower() for arg in argv)
    assert "--dangerously-skip-permissions" not in argv

    assert value_after(argv_of(second), flag) == tools
    assert value_after(argv_of(second), "--model") == MODEL


def test_child_environment_is_an_allow_list(harness: Harness) -> None:
    canaries = {
        "GITHUB_TOKEN": "canary-" + secrets.token_hex(8),
        "FIXTURE_SERVICE_TOKEN": "canary-" + secrets.token_hex(8),
        "FIXTURE_UNRELATED_VALUE": "canary-" + secrets.token_hex(8),
    }
    harness.set_plan([write_step("src/app/feature.py", "x = 1\n"), result_step("ok")])
    wt = harness.worktree()
    harness.runner(env=base_env(canaries)).run(agent_spec(), wt, PROMPT)

    child = harness.calls()[0]
    env = cast(dict[str, str], child["env"])
    for name, value in canaries.items():
        assert name not in env
        assert value not in env.values()
    assert not [name for name in env if name.upper().endswith("_API_KEY")]
    assert Path(env["TEMP"]).resolve() == (wt.path / ".tmp").resolve()
    assert Path(env["TMP"]).resolve() == (wt.path / ".tmp").resolve()
