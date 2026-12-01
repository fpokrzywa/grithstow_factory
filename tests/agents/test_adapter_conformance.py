"""S0-6 acceptance: one conformance suite runs both runners on the same plan.

Every case is parametrised over Claude and Codex, each with its own fake launcher. The
results must have the same fields, types and meaning for either vendor. S0-5's violation
cases and runtime key are imported, not copied. Codex-only argv, output and environment
rules live in test_codex_argv.py, test_codex_output.py and test_codex_env.py.
"""

from __future__ import annotations

import re
import secrets
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import cast

import pytest
from agent_support import (
    CLOCK_NOW,
    PROJECT,
    Harness,
    base_env,
    branch_head,
    commit_files,
    commit_trailers,
    expect_refusal,
    git,
    make_harness,
    raw,
    result_step,
    say,
    sha256_file,
    sleep_step,
    spawn_step,
    with_mode,
    write_step,
)
from codex_support import (
    CLAUDE,
    CODEX,
    PROFILE_IDS,
    PROFILES,
    PROMPT6,
    STORY6,
    Profile,
    assert_nothing_ran,
    child_recorded,
    execute,
    make_runner,
    put_job_in_build,
    spec_for,
    start_host,
)
from test_claude_redaction import runtime_key
from test_claude_resume import kill_quietly, pid_alive, wait_until
from test_claude_violations import CASES as VIOLATION_CASES
from test_claude_violations import Steps

from grithstow.agents import RunResult, RunStatus
from grithstow.jobs import FileJobStore

SHA = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
STALE_STAMP = "2001-01-01T00:00:00Z"
RULE_TEXT = "Never import, copy, port, or derive code"
API_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY")
Case = tuple[str, Steps, str | None]
VIOLATION_PAIRS: list[tuple[Profile, Case]] = [
    (p, case) for p in PROFILES for case in VIOLATION_CASES
]
VIOLATION_IDS = [f"{p.name}-{case[0]}" for p in PROFILES for case in VIOLATION_CASES]


def assert_result_shape(result: RunResult, profile: Profile) -> None:
    assert result.schema_version == 1
    assert isinstance(result.status, RunStatus)
    assert result.spec.vendor is profile.vendor
    assert result.story_id == STORY6
    assert SHA.fullmatch(result.base_sha), result.base_sha
    assert SHA.fullmatch(result.head_sha), result.head_sha
    assert isinstance(result.commits, tuple)
    assert isinstance(result.changed_paths, tuple)
    assert isinstance(result.violations, tuple)
    assert isinstance(result.final_message, str)
    assert isinstance(result.transcript, Path)
    assert SHA256.fullmatch(result.transcript_sha256)
    assert result.exit_code is None or type(result.exit_code) is int
    datetime.fromisoformat(result.started_at)
    assert type(result.minutes) is float
    assert result.tokens_in is None or type(result.tokens_in) is int
    assert result.tokens_out is None or type(result.tokens_out) is int
    assert result.error is None or isinstance(result.error, str)


def field_types(result: RunResult) -> dict[str, str]:
    return {
        name: type(getattr(result, name)).__name__
        for name in (
            "schema_version",
            "status",
            "spec",
            "story_id",
            "base_sha",
            "head_sha",
            "commits",
            "changed_paths",
            "violations",
            "final_message",
            "transcript",
            "transcript_sha256",
            "exit_code",
            "started_at",
            "minutes",
            "tokens_in",
            "tokens_out",
            "error",
        )
    }


# ---- result shape and the success path ---------------------------------------


def test_claude_and_codex_results_have_the_same_fields_and_types(
    tmp_path: Path,
) -> None:
    seen: dict[str, dict[str, str]] = {}
    for profile in PROFILES:
        folder = tmp_path / profile.name
        folder.mkdir()
        h = make_harness(folder)
        result = execute(
            h,
            profile,
            [
                write_step("src/app/feature.py", "x = 1\n"),
                say("editing"),
                result_step("done", input_tokens=812, output_tokens=143),
            ],
        )
        assert_result_shape(result, profile)
        assert result.status is RunStatus.OK, result.error
        seen[profile.name] = field_types(result)

    assert seen["claude"] == seen["codex"]


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_success_is_one_commit_with_trailers_and_a_transcript(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)
    result = execute(
        harness,
        profile,
        [
            write_step("src/app/feature.py", "def feature():\n    return 1\n"),
            write_step("docs/notes.md", "notes\n"),
            say("editing the feature"),
            result_step("done with the feature", input_tokens=812, output_tokens=143),
        ],
    )

    repo = harness.repo
    head = branch_head(repo, f"story/{STORY6}")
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

    trailers = commit_trailers(repo, head)
    assert f"Story: {STORY6}" in trailers
    assert f"Built-By: {profile.built_by}" in trailers
    assert "Attempt: 1" in trailers

    assert result.final_message == "done with the feature"
    assert result.tokens_in == 812
    assert result.tokens_out == 143
    assert datetime.fromisoformat(result.started_at) == CLOCK_NOW
    assert result.minutes >= 0

    expected = harness.state_dir / "transcripts" / STORY6 / "1-builder.jsonl"
    assert Path(result.transcript).resolve() == expected.resolve()
    assert expected.is_file()
    assert result.transcript_sha256 == sha256_file(expected)
    assert "done with the feature" in expected.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("profile", "usage"),
    [
        (CLAUDE, "absent"),
        (CLAUDE, "zero"),
        (CODEX, "absent"),
        (CODEX, "zero"),
    ],
    ids=["claude-absent", "claude-zero", "codex-absent", "codex-zero"],
)
def test_tokens_are_none_when_absent_or_zero(
    harness: Harness, profile: Profile, usage: str
) -> None:
    if usage == "absent":
        final = result_step("ok", usage=False)
    else:
        final = result_step("ok", input_tokens=0, output_tokens=0)
    result = execute(
        harness, profile, [write_step("src/app/feature.py", "x = 1\n"), final]
    )

    assert result.status is RunStatus.OK
    assert result.tokens_in is None
    assert result.tokens_out is None


# ---- no change, droppings, timeout ------------------------------------------


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_no_change_when_nothing_is_written(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)
    result = execute(harness, profile, [say("looked around"), result_step("nothing")])

    assert result.status is RunStatus.NO_CHANGE
    assert result.commits == ()
    assert result.changed_paths == ()
    assert result.head_sha == result.base_sha == wt.base_sha
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_droppings_alone_are_no_change(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)
    result = execute(
        harness,
        profile,
        [
            write_step(".remember/notes.md", "memory\n"),
            write_step(".codex/notes.md", "codex scratch\n"),
            result_step("noted"),
        ],
    )

    assert result.status is RunStatus.NO_CHANGE
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_droppings_are_never_staged(harness: Harness, profile: Profile) -> None:
    result = execute(
        harness,
        profile,
        [
            write_step(".remember/notes.md", "memory\n"),
            write_step(".codex/config-scratch.txt", "scratch\n"),
            write_step(".tmp/scratch.txt", "scratch\n"),
            write_step(".venv/marker.txt", "venv\n"),
            write_step("src/app/feature.py", "x = 1\n"),
            result_step("done"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.violations == ()
    assert result.changed_paths == ("src/app/feature.py",)
    head = branch_head(harness.repo, f"story/{STORY6}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_timeout_kills_the_whole_child_tree(harness: Harness, profile: Profile) -> None:
    marker = harness.root / f"{profile.name}-grandchild.txt"
    wt = harness.worktree(STORY6)
    harness.set_plan([spawn_step(marker, delay=2.5), sleep_step(60)])

    result = make_runner(profile, harness).run(
        spec_for(profile, timeout_s=1), wt, PROMPT6
    )

    assert result.status is RunStatus.TIMEOUT
    assert result.commits == ()
    assert result.head_sha == result.base_sha
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha
    # The grandchild would write the marker about 2.5 seconds after it started.
    time.sleep(4.0)
    assert not marker.exists(), "a grandchild outlived the timeout"


# ---- agent errors and rate limits -------------------------------------------


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_no_final_result_is_agent_error(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)

    result = execute(harness, profile, [say("starting")])

    assert result.status is RunStatus.AGENT_ERROR
    assert result.error is not None
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_non_zero_exit_is_agent_error(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [say("starting"), result_step("gave up", error=True)],
        exit_code=2,
    )

    assert result.status is RunStatus.AGENT_ERROR
    assert result.exit_code == 2
    assert result.error is not None
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_unreadable_output_is_agent_error(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [raw("this line is not json {{{"), raw("nor this")],
    )

    assert result.status is RunStatus.AGENT_ERROR
    assert result.exit_code == 0
    assert result.error is not None
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_usage_limit_message_is_rate_limited(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [result_step(profile.rate_limit, error=True)],
        exit_code=1,
    )

    assert result.status is RunStatus.RATE_LIMITED
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


# ---- policy violations ------------------------------------------------------


@pytest.mark.parametrize(("profile", "case"), VIOLATION_PAIRS, ids=VIOLATION_IDS)
def test_policy_violation_commits_nothing_and_keeps_the_worktree(
    harness: Harness, profile: Profile, case: Case
) -> None:
    name, steps_for, expected = case
    wt = harness.worktree(STORY6)
    harness.set_plan([*steps_for(harness, wt.path), result_step("done")])

    result = make_runner(profile, harness).run(spec_for(profile), wt, PROMPT6)

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert result.violations, f"{name}: no violation was listed"
    if expected is not None:
        assert any(expected in item for item in result.violations), result.violations
    assert result.commits == ()
    assert result.head_sha == result.base_sha
    assert branch_head(harness.repo, f"story/{STORY6}") == result.base_sha
    assert wt.path.is_dir(), "the worktree was removed as evidence"
    assert (wt.path / "src/app/feature.py").is_file()


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_read_only_run_that_changes_nothing_is_ok(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [say("reviewed the diff"), result_step("looks fine")],
        mode="read_only",
        role="reviewer",
    )

    assert result.status is RunStatus.OK
    assert result.violations == ()
    assert result.commits == ()
    assert result.head_sha == result.base_sha == wt.base_sha
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_read_only_run_that_edits_inside_touches_is_a_violation(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [write_step("src/app/feature.py", "x = 1\n"), result_step("changed it")],
        mode="read_only",
        role="reviewer",
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("src/app/feature.py" in item for item in result.violations)
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha
    assert (wt.path / "src/app/feature.py").is_file()


# ---- the child's input and environment --------------------------------------


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_prompt_goes_on_stdin_after_the_factory_rules(
    harness: Harness, profile: Profile
) -> None:
    execute(harness, profile, [result_step("first")])

    call = harness.calls()[0]
    stdin = str(call["stdin"])
    argv = cast(list[str], call["argv"])
    assert PROMPT6 in stdin
    assert all(PROMPT6 not in arg for arg in argv)
    assert RULE_TEXT in stdin
    assert stdin.index(RULE_TEXT) < stdin.index(PROMPT6)
    assert "worker" in stdin.lower()


@pytest.mark.parametrize(
    ("profile", "key"),
    [(p, key) for p in PROFILES for key in API_KEYS],
    ids=[f"{p.name}-{key}" for p in PROFILES for key in API_KEYS],
)
def test_api_key_for_either_vendor_refuses_the_run_before_start(
    harness: Harness, profile: Profile, key: str
) -> None:
    value = "canary-" + secrets.token_hex(12)
    wt = harness.worktree(STORY6)
    harness.set_plan([result_step("should not run")])

    error = expect_refusal(
        lambda: make_runner(profile, harness, env=base_env({key: value})).run(
            spec_for(profile), wt, PROMPT6
        )
    )

    assert value not in str(error)
    assert_nothing_ran(harness, wt.base_sha)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_unprepared_worktree_is_refused(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)
    missing = replace(wt, path=harness.root / "never-created")
    harness.set_plan([result_step("should not run")])

    expect_refusal(
        lambda: make_runner(profile, harness).run(spec_for(profile), missing, PROMPT6)
    )

    assert_nothing_ran(harness, wt.base_sha)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_folder_that_is_not_a_registered_worktree_is_refused(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)
    plain = harness.work_root / "plain-folder"
    plain.mkdir(parents=True)
    harness.set_plan([result_step("should not run")])

    expect_refusal(
        lambda: make_runner(profile, harness).run(
            spec_for(profile), replace(wt, path=plain), PROMPT6
        )
    )

    assert_nothing_ran(harness, wt.base_sha)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_worktree_on_another_branch_is_refused(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)
    git(wt.path, "switch", "-q", "-c", "elsewhere")
    harness.set_plan([write_step("src/app/feature.py", "x = 1\n"), result_step("no")])

    expect_refusal(
        lambda: make_runner(profile, harness).run(spec_for(profile), wt, PROMPT6)
    )

    assert harness.calls() == []
    assert not (wt.path / "src/app/feature.py").exists()
    assert branch_head(harness.repo, f"story/{STORY6}") == wt.base_sha


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_unknown_mode_is_refused(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)
    harness.set_plan([result_step("should not run")])
    spec = with_mode(spec_for(profile), "full_access")

    expect_refusal(lambda: make_runner(profile, harness).run(spec, wt, PROMPT6))

    assert_nothing_ran(harness, wt.base_sha)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_missing_program_is_refused(harness: Harness, profile: Profile) -> None:
    wt = harness.worktree(STORY6)
    harness.set_plan([result_step("should not run")])
    absent: Path = harness.root / "bin" / "no-such-launcher"

    expect_refusal(
        lambda: make_runner(profile, harness, program=absent).run(
            spec_for(profile), wt, PROMPT6
        )
    )

    assert_nothing_ran(harness, wt.base_sha)


# ---- redaction --------------------------------------------------------------


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_runtime_secret_is_redacted_from_transcript_and_result(
    harness: Harness, profile: Profile
) -> None:
    key = runtime_key()
    body = key[len("sk-ant-api03-") : len("sk-ant-api03-") + 24]
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        profile,
        [
            write_step("src/app/feature.py", "x = 1\n"),
            say(f"the configured key is {key}"),
            result_step(f"finished; the key was {key}"),
        ],
    )

    assert result.status is RunStatus.OK
    assert result.final_message
    assert key not in result.final_message
    assert body not in result.final_message

    transcript = Path(result.transcript)
    assert transcript.is_file()
    stored = transcript.read_bytes().decode("utf-8")
    assert key not in stored
    assert body not in stored
    assert result.transcript_sha256 == sha256_file(transcript)
    assert branch_head(harness.repo, f"story/{STORY6}") == result.head_sha
    assert result.head_sha != wt.base_sha


# ---- orphan recovery --------------------------------------------------------


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_orphan_of_an_earlier_run_is_stopped_before_a_new_run(
    harness: Harness, profile: Profile
) -> None:
    orphan_pid_file = harness.root / f"{profile.name}-orphan.pid"
    harness.set_plan([say("working"), sleep_step(120)], pid_file=orphan_pid_file)
    wt = harness.worktree(STORY6)
    put_job_in_build(harness)
    host = start_host(harness, profile)
    orphan: int | None = None
    try:
        wait_until(
            lambda: orphan_pid_file.is_file() and child_recorded(harness),
            60,
        )
        orphan = int(orphan_pid_file.read_text(encoding="utf-8"))
        host.kill()
        host.wait(timeout=30)

        harness.set_plan(
            [write_step("src/app/feature.py", "x = 1\n"), result_step("resumed")]
        )
        result = make_runner(profile, harness).run(spec_for(profile), wt, PROMPT6)

        assert result.status is RunStatus.OK
        assert not pid_alive(orphan), "the orphan survived the resume"
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=30)
        if orphan is not None and pid_alive(orphan):
            kill_quietly(orphan)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_reused_pid_with_another_start_time_is_left_alone(
    harness: Harness, profile: Profile
) -> None:
    wt = harness.worktree(STORY6)
    put_job_in_build(harness)
    unrelated = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with FileJobStore(harness.state_dir, PROJECT) as store:
            store.note(STORY6, child_pid=unrelated.pid, child_started=STALE_STAMP)

        harness.set_plan(
            [write_step("src/app/feature.py", "x = 1\n"), result_step("resumed")]
        )
        result = make_runner(profile, harness).run(spec_for(profile), wt, PROMPT6)

        assert result.status is RunStatus.OK
        assert unrelated.poll() is None, "the run stopped a process it did not start"
    finally:
        unrelated.kill()
        unrelated.wait(timeout=30)
