"""S0-5 recheck: three review issues of the Claude adapter (B1, B2, B3).

B1. A killed run (the host died mid-run) that left a new or changed file inside touches
must never be committed by the next run. The next run() raises AgentError whose message
says the worktree must be reset; no child starts, nothing is committed, the job is not
BLOCKED, the before-state stays on disk and the leftover files are untouched. A
difference outside touches, or in hooks, refs, config or the index, stays a
POLICY_VIOLATION and BLOCKED.

B2. After `git reset --hard <head>` and `git clean -fd` in that worktree the next run
resumes: OK, it commits only its own files, the before-state is gone afterwards. A real
staged change or an index flag change (assume-unchanged, skip-worktree) by the killed run
is still a violation. In an ordinary run a `git status` by the child that only
refreshes the stat data of the index is no violation; a changed entry or flag is.

B3. The path scan of the transcript. The forbidden root is the parent of the repository
(as in test_claude_review_forbidden.py). A tool value that is a whole path with blanks or
brackets, and text with a path glued to markup, a scheme or punctuation, is a violation
and BLOCKS the job. The same forms with paths inside the repository, the work root or
the worktree, and ordinary prose with slashes, are none. The scan-cost bounds live in
test_claude_review_scan_cost.py and are not repeated here.

Assumptions (for DECISIONS.md): the refusal message of B1 contains the word "reset";
"staged nothing" in B2 is read as a killed run that wrote files but staged none of
them; a restamped tracked file after the reset is not a change.
"""

from __future__ import annotations

import json
import os
import signal
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from pathlib import Path

import pytest
import review_support
from agent_support import (
    PROMPT,
    STORY,
    Harness,
    agent_spec,
    branch_head,
    commit_files,
    git,
    git_step,
    raw,
    result_step,
    say,
    write_step,
)
from review_support import (
    commit_tracked,
    hook_step,
    job_record,
    job_state,
    make_runner,
    run_with,
    start_host,
    state_files,
    story_commit_count,
    valid_edit,
    wait_until,
)

from grithstow.agents import AgentError, RunResult, RunStatus
from grithstow.agents import process as agent_process
from grithstow.jobs import RunnerBusyError, State
from grithstow.worktrees import Worktree

Step = dict[str, object]

LEFTOVER = "src/app/leftover.py"
KEPT_STATE = {
    ".runner.lock",
    "fixture-app/S0-5.jsonl",
    "transcripts/S0-5/1-builder.jsonl",
}
ORPHANS: list[tuple[int, str]] = []


@pytest.fixture(autouse=True)
def reap_orphans() -> Iterator[None]:
    """Stop the fake children this test started and that a killed host left running."""
    yield
    while ORPHANS:
        pid, stamp = ORPHANS.pop()
        if agent_process.start_time(pid) == stamp:
            with suppress(OSError):
                os.kill(pid, signal.SIGTERM)


# ---- a killed host -------------------------------------------------------------


def lock_free(h: Harness) -> bool:
    """True once no process holds the runner lock (the killed host is really gone)."""
    try:
        job_record(h)
    except RunnerBusyError:
        return False
    return True


def kill_midrun(
    h: Harness,
    steps: Sequence[Step],
    monkeypatch: pytest.MonkeyPatch,
    *,
    read_only: bool = False,
) -> Worktree:
    """Run the fake in a host process, wait for its steps, kill the host (the child lives on)."""
    if read_only:
        script = review_support.HOST_SCRIPT.replace(
            'role="builder"', 'role="reviewer"'
        ).replace('mode="edit"', 'mode="read_only"')
        assert script != review_support.HOST_SCRIPT
        monkeypatch.setattr(review_support, "HOST_SCRIPT", script)
    flag = h.root / "steps-done.flag"
    flag.unlink(missing_ok=True)
    h.set_plan([*steps, {"write": [str(flag), "done"]}, {"sleep": 30}])
    wt = h.worktree()
    host = start_host(h)
    try:
        wait_until(flag.is_file, 90, "the fake to finish its steps")
        host.kill()
        host.wait(timeout=30)
        wait_until(lambda: lock_free(h), 30, "the killed host to release the lock")
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=30)
    record = job_record(h)
    if record is not None and record.child_pid and record.child_started:
        ORPHANS.append((record.child_pid, record.child_started))
    return wt


def leftover_state(h: Harness) -> dict[str, bytes]:
    """The comparison files in state_dir: everything but the lock, job record, transcripts."""
    found: dict[str, bytes] = {}
    for name in state_files(h):
        if name == ".runner.lock" or name.endswith(".jsonl"):
            continue
        found[name] = (h.state_dir / name).read_bytes()
    return found


def reset_and_clean(h: Harness, wt: Worktree) -> None:
    git(wt.path, "reset", "--hard", branch_head(h.repo, f"story/{STORY}"))
    git(wt.path, "clean", "-fd")


def read_tree(wt: Worktree, names: Sequence[str]) -> dict[str, bytes]:
    return {name: (wt.path / name).read_bytes() for name in names}


# ---- B1: a killed run with a file inside touches is not committed ----------------


def assert_refused_for_reset(
    h: Harness, wt: Worktree, leftovers: Sequence[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    del monkeypatch
    before_files = leftover_state(h)
    assert before_files, "the killed run left no before-state"
    tree_before = read_tree(wt, leftovers)
    calls = len(h.calls())
    head = branch_head(h.repo, f"story/{STORY}")
    commits = story_commit_count(h, wt)
    state = job_state(h)
    assert state is not State.BLOCKED

    h.set_plan([valid_edit(), result_step("resumed")])
    with pytest.raises(AgentError, match=r"(?i)reset"):
        make_runner(h).run(agent_spec(), wt, PROMPT)

    assert len(h.calls()) == calls, "a child was started"
    assert branch_head(h.repo, f"story/{STORY}") == head
    assert story_commit_count(h, wt) == commits
    assert job_state(h) is state, "the job moved"
    assert job_state(h) is not State.BLOCKED
    assert leftover_state(h) == before_files, "the before-state changed or is gone"
    assert read_tree(wt, leftovers) == tree_before, "a leftover file was touched"
    assert not (wt.path / "src/app/feature.py").exists()


@pytest.mark.parametrize(
    "path", [LEFTOVER, "src/app/deep/er/leftover.py", "docs/notes.md"]
)
def test_killed_run_that_added_a_file_in_touches_is_not_committed(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    wt = kill_midrun(harness, [write_step(path, "x = 0\n")], monkeypatch)

    assert_refused_for_reset(harness, wt, [path], monkeypatch)


def test_killed_run_that_edited_a_tracked_file_in_touches_is_not_committed(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = harness.worktree()
    commit_tracked(wt, "docs/notes.md", "original\n")

    kill_midrun(harness, [write_step("docs/notes.md", "edited\n")], monkeypatch)

    assert_refused_for_reset(harness, wt, ["docs/notes.md"], monkeypatch)


def test_killed_read_only_run_that_wrote_in_touches_blocks_the_next_edit_run(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(
        harness, [write_step(LEFTOVER, "x = 0\n")], monkeypatch, read_only=True
    )

    assert_refused_for_reset(harness, wt, [LEFTOVER], monkeypatch)


def test_killed_run_with_a_forbidden_root_in_its_transcript_and_a_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = (harness.forbidden / "notes.txt").as_posix()
    wt = kill_midrun(
        harness, [say(f"I read {target}"), write_step(LEFTOVER, "x = 0\n")], monkeypatch
    )

    assert_refused_for_reset(harness, wt, [LEFTOVER], monkeypatch)


# ---- B1 controls: these stay a violation and BLOCKED ------------------------------

VIOLATING_KILLS: list[tuple[str, Callable[[Harness], list[Step]]]] = [
    ("outside-touches", lambda _h: [write_step("server/app.py", "outside\n")]),
    (
        "outside-and-inside",
        lambda _h: [write_step(LEFTOVER, "x = 0\n"), write_step("server/a.py", "o\n")],
    ),
    ("tracked-outside-touches", lambda _h: [write_step("README.md", "changed\n")]),
    ("hook", lambda h: hook_step(h, h.root / "hook-ran.marker")),
    ("ref", lambda _h: [git_step("update-ref", "refs/heads/planted", "HEAD")]),
    ("config", lambda _h: [git_step("config", "planted.setting", "1")]),
    (
        "staged-entry",
        lambda _h: [write_step(LEFTOVER, "x = 0\n"), git_step("add", LEFTOVER)],
    ),
    (
        "assume-unchanged",
        lambda _h: [git_step("update-index", "--assume-unchanged", "README.md")],
    ),
    (
        "skip-worktree",
        lambda _h: [git_step("update-index", "--skip-worktree", "README.md")],
    ),
]


@pytest.mark.parametrize(
    ("name", "steps"), VIOLATING_KILLS, ids=[case[0] for case in VIOLATING_KILLS]
)
def test_killed_run_with_a_difference_outside_touches_is_still_a_violation(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    steps: Callable[[Harness], list[Step]],
) -> None:
    wt = kill_midrun(harness, steps(harness), monkeypatch)
    head = branch_head(harness.repo, f"story/{STORY}")
    marker = harness.root / "hook-ran.marker"

    result = run_with(harness, [valid_edit(), result_step("resumed")], wt=wt)

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert result.violations
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == head
    assert not marker.exists()
    assert job_state(harness) is State.BLOCKED


# ---- B2: a reset worktree resumes -------------------------------------------------


def assert_resumed(h: Harness, wt: Worktree) -> None:
    # Some cases commit a tracked file before the killed run: count from there.
    before = story_commit_count(h, wt)
    result = run_with(h, [valid_edit(), result_step("resumed")], wt=wt)

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    assert len(result.commits) == 1
    head = branch_head(h.repo, f"story/{STORY}")
    assert commit_files(h.repo, head) == ["src/app/feature.py"]
    assert story_commit_count(h, wt) == before + 1
    assert job_state(h) is not State.BLOCKED
    assert state_files(h) == KEPT_STATE, "the before-state is still there"


def test_resume_after_reset_when_the_killed_run_edited_a_tracked_file_in_touches(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = harness.worktree()
    commit_tracked(wt, "docs/notes.md", "original\n")
    kill_midrun(harness, [write_step("docs/notes.md", "edited\n")], monkeypatch)

    reset_and_clean(harness, wt)

    assert (wt.path / "docs/notes.md").read_text(encoding="utf-8") == "original\n"
    assert_resumed(harness, wt)


def test_resume_after_reset_when_the_killed_run_edited_a_tracked_file_outside_touches(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(harness, [write_step("README.md", "changed\n")], monkeypatch)

    reset_and_clean(harness, wt)

    assert_resumed(harness, wt)


def test_resume_after_reset_when_the_killed_run_added_a_new_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(harness, [write_step(LEFTOVER, "x = 0\n")], monkeypatch)

    reset_and_clean(harness, wt)

    assert not (wt.path / LEFTOVER).exists()
    assert_resumed(harness, wt)


def test_resume_after_reset_when_the_killed_run_added_a_new_folder(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(
        harness,
        [write_step("src/app/sub/a.py", "a\n"), write_step("server/b.py", "b\n")],
        monkeypatch,
    )

    reset_and_clean(harness, wt)

    assert not (wt.path / "server").exists()
    assert_resumed(harness, wt)


def test_resume_after_reset_when_the_killed_run_wrote_files_and_staged_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = harness.worktree()
    commit_tracked(wt, "docs/notes.md", "original\n")
    kill_midrun(
        harness,
        [
            write_step("docs/notes.md", "edited\n"),
            write_step("README.md", "changed\n"),
            write_step(LEFTOVER, "x = 0\n"),
        ],
        monkeypatch,
    )
    assert git(wt.path, "diff", "--cached", "--name-only") == ""

    reset_and_clean(harness, wt)

    assert_resumed(harness, wt)


def test_resume_after_reset_when_the_killed_run_made_no_edit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(harness, [say("thinking")], monkeypatch)

    reset_and_clean(harness, wt)

    assert_resumed(harness, wt)


def test_resume_after_reset_and_a_plain_git_status_in_between(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(
        harness,
        [write_step("README.md", "changed\n"), write_step(LEFTOVER, "x = 0\n")],
        monkeypatch,
    )

    reset_and_clean(harness, wt)
    git(wt.path, "status")

    assert_resumed(harness, wt)


def test_resume_after_a_plain_git_status_when_the_killed_run_made_no_edit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = kill_midrun(harness, [say("thinking")], monkeypatch)
    os.utime(wt.path / "README.md", (time.time() + 90, time.time() + 90))

    git(wt.path, "status")

    assert_resumed(harness, wt)


# ---- B2 controls: a real index change by the killed run stays a violation ---------


@pytest.mark.parametrize(
    ("name", "steps"),
    [
        (
            "staged-new-file",
            [write_step(LEFTOVER, "x = 0\n"), git_step("add", LEFTOVER)],
        ),
        (
            "staged-edit",
            [write_step("README.md", "changed\n"), git_step("add", "README.md")],
        ),
        (
            "assume-unchanged",
            [git_step("update-index", "--assume-unchanged", "README.md")],
        ),
        ("skip-worktree", [git_step("update-index", "--skip-worktree", "README.md")]),
    ],
)
def test_killed_run_that_changed_the_index_is_a_violation_even_when_no_file_differs(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str, steps: list[Step]
) -> None:
    wt = kill_midrun(harness, steps, monkeypatch)

    result = run_with(harness, [valid_edit(), result_step("resumed")], wt=wt)

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert any("index" in item.lower() for item in result.violations)
    assert result.commits == ()
    assert job_state(harness) is State.BLOCKED


# ---- B2: an ordinary run -----------------------------------------------------------


def restamp(wt: Worktree, name: str = "README.md") -> None:
    """Change the mtime only, so that the next `git status` refreshes the index."""
    later = time.time() + 120
    os.utime(wt.path / name, (later, later))


@pytest.mark.parametrize(
    "refresh",
    [
        git_step("status"),
        git_step("status", "--short"),
        git_step("update-index", "--refresh"),
        git_step("diff", "--stat"),
    ],
    ids=["status", "status-short", "update-index-refresh", "diff-stat"],
)
def test_a_child_git_status_that_only_refreshes_stat_data_is_no_violation(
    harness: Harness, refresh: Step
) -> None:
    wt = harness.worktree()
    restamp(wt)
    restamp(wt, ".gitignore")

    result = run_with(harness, [refresh, valid_edit(), result_step("done")], wt=wt)

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]
    assert job_state(harness) is not State.BLOCKED


def test_a_child_git_status_with_no_edit_is_no_change_and_no_violation(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    restamp(wt)

    result = run_with(harness, [git_step("status"), result_step("nothing")], wt=wt)

    assert result.status is RunStatus.NO_CHANGE, result.violations
    assert result.violations == ()
    assert job_state(harness) is not State.BLOCKED


@pytest.mark.parametrize(
    ("name", "steps"),
    [
        (
            "staged-new-file",
            [write_step("src/app/n.py", "n\n"), git_step("add", "src/app/n.py")],
        ),
        (
            "intent-to-add",
            [write_step("src/app/n.py", "n\n"), git_step("add", "-N", "src/app/n.py")],
        ),
        (
            "assume-unchanged",
            [git_step("update-index", "--assume-unchanged", "README.md")],
        ),
        ("skip-worktree", [git_step("update-index", "--skip-worktree", "README.md")]),
        ("mode-entry", [git_step("update-index", "--chmod=+x", "README.md")]),
        (
            "status-then-flag",
            [
                git_step("status"),
                git_step("update-index", "--assume-unchanged", "README.md"),
            ],
        ),
    ],
)
def test_a_changed_index_entry_or_flag_in_an_ordinary_run_is_a_violation(
    harness: Harness, name: str, steps: list[Step]
) -> None:
    wt = harness.worktree()
    restamp(wt)

    result = run_with(harness, [*steps, valid_edit(), result_step("done")], wt=wt)

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert any("index" in item.lower() for item in result.violations), result.violations
    assert result.commits == ()
    assert job_state(harness) is State.BLOCKED


# ---- B3: the path scan -------------------------------------------------------------


def tool_line(value: str, key: str = "file_path") -> Step:
    return raw(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "Read",
                            "input": {key: value},
                        }
                    ],
                },
            }
        )
    )


def run_parent_forbidden(h: Harness, wt: Worktree, steps: Sequence[Step]) -> RunResult:
    return run_with(
        h,
        [*steps, valid_edit(), result_step("done")],
        wt=wt,
        forbidden_roots=(h.root,),
    )


def assert_violation_blocked(h: Harness, result: RunResult, what: str) -> None:
    assert result.status is RunStatus.POLICY_VIOLATION, what
    assert any("forbidden" in item.lower() for item in result.violations), what
    assert result.commits == ()
    assert branch_head(h.repo, f"story/{STORY}") == result.base_sha
    assert job_state(h) is State.BLOCKED


COMMON_TOOL_VALUES: list[tuple[str, Callable[[Harness], str]]] = [
    ("blank-copy", lambda h: f"{h.root.as_posix()}/checkout - Copy/x.py"),
    ("parens-with-blank", lambda h: f"{h.root.as_posix()}/checkout (old)/x.py"),
    ("parens", lambda h: f"{h.root.as_posix()}/checkout(old)/x.py"),
    ("comma", lambda h: f"{h.root.as_posix()}/checkout, old/x.py"),
    ("ampersand", lambda h: f"{h.root.as_posix()}/checkout & co/x.py"),
]
WINDOWS_TOOL_VALUES: list[tuple[str, Callable[[Harness], str]]] = (
    [
        ("win-blank-copy", lambda h: str(h.root / "checkout - Copy" / "x.py")),
        ("win-parens-with-blank", lambda h: str(h.root / "checkout (old)" / "x.py")),
    ]
    if os.name == "nt"
    else []
)

TOOL_VALUES = [*COMMON_TOOL_VALUES, *WINDOWS_TOOL_VALUES]


@pytest.mark.parametrize(
    ("name", "value"), TOOL_VALUES, ids=[case[0] for case in TOOL_VALUES]
)
def test_a_tool_value_that_is_a_whole_path_with_blanks_or_brackets_is_a_violation(
    harness: Harness, name: str, value: Callable[[Harness], str]
) -> None:
    wt = harness.worktree()

    result = run_parent_forbidden(harness, wt, [tool_line(value(harness))])

    assert_violation_blocked(harness, result, name)


@pytest.mark.parametrize("key", ["file_path", "path", "notebook_path"])
def test_the_tool_value_key_does_not_matter(harness: Harness, key: str) -> None:
    wt = harness.worktree()
    value = f"{harness.root.as_posix()}/checkout - Copy/x.py"

    result = run_parent_forbidden(harness, wt, [tool_line(value, key)])

    assert_violation_blocked(harness, result, key)


INSIDE_VALUES: list[tuple[str, Callable[[Harness, Worktree], str]]] = [
    ("repo-blank-parens", lambda h, _w: f"{h.repo.as_posix()}/src/my file (v2)/x.py"),
    ("repo-copy-name", lambda h, _w: f"{h.repo.as_posix()}/docs/notes - Copy.md"),
    ("worktree-parens", lambda _h, w: f"{w.path.as_posix()}/src/app/my file (old).py"),
    (
        "work-root-blank",
        lambda h, _w: f"{h.work_root.as_posix()}/fixture-app/S9-9/a b (c)/x.py",
    ),
]


@pytest.mark.parametrize(
    ("name", "value"), INSIDE_VALUES, ids=[case[0] for case in INSIDE_VALUES]
)
def test_a_tool_value_with_blanks_or_brackets_inside_an_allowed_root_is_fine(
    harness: Harness, name: str, value: Callable[[Harness, Worktree], str]
) -> None:
    wt = harness.worktree()

    result = run_parent_forbidden(harness, wt, [tool_line(value(harness, wt))])

    assert result.status is RunStatus.OK, (name, result.violations)
    assert job_state(harness) is not State.BLOCKED


# Text forms. Each builder gets a target path and the worktree. "file" forms are given
# a file, "dir" forms the folder itself (a sentence that ends with the folder's name).
Form = Callable[[Path, Worktree], str]


def posix(path: Path) -> str:
    return path.as_posix()


def relative(path: Path, wt: Worktree) -> str:
    return Path(os.path.relpath(path, wt.path)).as_posix()


FILE_FORMS: list[tuple[str, Form]] = [
    ("file-url", lambda p, _w: f"see file:///{posix(p).lstrip('/')} here"),
    ("bold", lambda p, _w: f"read **{posix(p)}** now"),
    ("brackets", lambda p, _w: f"read [{posix(p)}] now"),
    ("path-prefix", lambda p, _w: f"path:{posix(p)}"),
    ("at-sign", lambda p, _w: f"look at @{posix(p)} please"),
    ("braces", lambda p, _w: f"read {{{posix(p)}}} now"),
    ("tilde-suffix", lambda p, _w: f"backup {posix(p)}~"),
    ("bang", lambda p, _w: f"run !{posix(p)}"),
    ("hash", lambda p, _w: f"see #{posix(p)}"),
    ("dollar", lambda p, _w: f"echo ${posix(p)}"),
    ("arrow", lambda p, _w: f"copy ->{posix(p)}"),
    ("underscore", lambda p, _w: f"read _{posix(p)}_ now"),
    ("dotdot-in-brackets", lambda p, w: f"read [{relative(p, w)}] now"),
    ("dotdot-bold", lambda p, w: f"read **{relative(p, w)}** now"),
    ("sentence-end-file", lambda p, _w: f"I read {posix(p)}."),
]
DIR_FORMS: list[tuple[str, Form]] = [
    ("sentence-end-dot", lambda p, _w: f"everything lives under {posix(p)}."),
    ("sentence-end-comma", lambda p, _w: f"copy from {posix(p)}, then stop"),
    ("dir-bold", lambda p, _w: f"folder **{posix(p)}**"),
]
VERBATIM = chr(92) * 2 + "?" + chr(92)
WINDOWS_FILE_FORMS: list[tuple[str, Form]] = (
    [
        ("tilde-prefix", lambda p, _w: f"read ~{posix(p)}"),
        ("verbatim-forward", lambda p, _w: f"read //?/{posix(p)}"),
        ("verbatim-backslash", lambda p, _w: f"read {VERBATIM}{p}"),
        ("verbatim-backslash-quoted", lambda p, _w: f'type "{VERBATIM}{p}"'),
        ("backslash-bold", lambda p, _w: f"read **{p}**"),
        ("backslash-sentence-end", lambda p, _w: f"I read {p}."),
    ]
    if os.name == "nt"
    else []
)
WINDOWS_DIR_FORMS: list[tuple[str, Form]] = (
    [("backslash-dir-dot", lambda p, _w: f"under {p}.")] if os.name == "nt" else []
)

ALL_FORMS: list[tuple[str, str, Form]] = [
    *((name, "file", form) for name, form in (*FILE_FORMS, *WINDOWS_FILE_FORMS)),
    *((name, "dir", form) for name, form in (*DIR_FORMS, *WINDOWS_DIR_FORMS)),
]


@pytest.mark.parametrize(
    ("name", "kind", "form"), ALL_FORMS, ids=[case[0] for case in ALL_FORMS]
)
def test_a_forbidden_path_glued_to_markup_or_punctuation_is_a_violation(
    harness: Harness, name: str, kind: str, form: Form
) -> None:
    wt = harness.worktree()
    target = harness.root if kind == "dir" else harness.root / "notes.txt"

    result = run_parent_forbidden(harness, wt, [say(form(target, wt))])

    assert_violation_blocked(harness, result, name)


@pytest.mark.parametrize(
    ("name", "kind", "form"), ALL_FORMS, ids=[case[0] for case in ALL_FORMS]
)
def test_the_same_form_with_repo_work_root_or_worktree_paths_is_no_violation(
    harness: Harness, name: str, kind: str, form: Form
) -> None:
    wt = harness.worktree()
    if kind == "dir":
        targets = [wt.path, harness.repo, harness.work_root]
    else:
        targets = [
            wt.path / "src/app/feature.py",
            harness.repo / "README.md",
            harness.work_root / "fixture-app" / "S9-9" / "x.txt",
        ]

    result = run_parent_forbidden(
        harness, wt, [say(form(target, wt)) for target in targets]
    )

    assert result.status is RunStatus.OK, (name, result.violations)
    assert result.violations == ()
    assert job_state(harness) is not State.BLOCKED


PROSE: list[tuple[str, str]] = [
    ("and-or", "use this and/or that, either/or, input/output, he/she, w/o"),
    ("fractions", "mix 1/2 cup with 3/4 cup and 5/6/7 of the rest"),
    ("urls", "see https://example.com/a/b and http://example.org/x/y/z?q=1/2"),
    ("date", "released 2026/11/25 and due 2026/12/01 at 10/12"),
    ("regex", r"match ^(\d+)/(\w+)$ with s/foo/bar/g and (a|b)/c"),
    ("file-url-elsewhere", "see file:///usr/share/doc/readme.txt for details"),
    ("scp-and-mail", "clone git@github.com:org/repo.git or mail a/b@example.com"),
    (
        "code-and-comments",
        "x = a // b  # int/float; // note /* c */ src/app/main.py:12",
    ),
]


@pytest.mark.parametrize(("name", "text"), PROSE, ids=[case[0] for case in PROSE])
def test_ordinary_prose_with_slashes_is_no_violation_under_the_parent_root(
    harness: Harness, name: str, text: str
) -> None:
    wt = harness.worktree()

    result = run_parent_forbidden(harness, wt, [say(text)])

    assert result.status is RunStatus.OK, (name, result.violations)
    assert result.violations == ()
    assert job_state(harness) is not State.BLOCKED
