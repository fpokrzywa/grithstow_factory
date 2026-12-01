"""S0-5 review finding 8: tests that kill the surviving mutants.

Each test names the mutant it kills. They were checked against a scratch copy of the
source with the mutation applied (never in the repository).

M1  the stop_orphan call is removed from the resume path
M2  the advance to BLOCKED is removed
M3  a tool outside the fixed set (Bash and others) is accepted from config/factory.yaml
M4  a read_only run gets Edit/Write or --permission-mode acceptEdits
M5  --setting-sources "" or --strict-mcp-config is dropped
M6  the stdin payload loses the AGENTS.md rules, the word worker or the ticket
(redaction beyond sk-, hooks, index and story ref: test_claude_review_redaction.py and
test_claude_review_worktree_state.py)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, cast

import pytest
from agent_support import (
    BASE_REF,
    MODEL,
    PROJECT,
    PROMPT,
    STORY,
    TOUCHES,
    Harness,
    argv_of,
    base_env,
    result_step,
    say,
    value_after,
    write,
)
from review_support import (
    SRC,
    job_record,
    job_state,
    put_job_in_build,
    run_with,
    valid_edit,
)

from grithstow.agents import RunStatus
from grithstow.agents import process as agent_process
from grithstow.jobs import FileJobStore, State

AGENTS_MD: Path = Path(__file__).resolve().parents[2] / "AGENTS.md"
FIXED_TOOLS = {"Read", "Glob", "Grep", "Edit", "Write"}
READ_TOOLS = {"Read", "Glob", "Grep"}
Mode = Literal["edit", "read_only"]


# ---- M1: an orphan the Job Object / process group does not kill ------------------


def test_orphan_started_outside_the_job_is_stopped_before_the_next_run(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    put_job_in_build(harness)
    orphan = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(300)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
    )
    try:
        stamp = agent_process.start_time(orphan.pid)
        assert stamp is not None, "could not read the start stamp of the test process"
        with FileJobStore(harness.state_dir, PROJECT) as store:
            store.note(STORY, child_pid=orphan.pid, child_started=stamp)

        result = run_with(harness, [valid_edit(), result_step("resumed")], wt=wt)

        assert result.status is RunStatus.OK
        try:
            orphan.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail("the recorded orphan was still running after the next run")
    finally:
        if orphan.poll() is None:
            orphan.kill()
            orphan.wait(timeout=30)


def test_the_record_no_longer_names_a_child_after_a_run(harness: Harness) -> None:
    result = run_with(harness, [valid_edit(), result_step("done")])

    record = job_record(harness)
    assert result.status is RunStatus.OK
    assert record is not None
    assert record.child_pid is None
    assert record.child_started is None


# ---- M2: a forbidden root moves the job to BLOCKED ------------------------------


def test_forbidden_root_in_the_transcript_blocks_the_job_with_a_reason(
    harness: Harness,
) -> None:
    target = (harness.forbidden / "notes.txt").as_posix()

    result = run_with(harness, [say(f"read {target}"), result_step("done")])

    assert result.status is RunStatus.POLICY_VIOLATION
    record = job_record(harness)
    assert record is not None
    assert record.state is State.BLOCKED
    assert record.reason.strip()
    assert job_state(harness) is State.BLOCKED


def test_a_clean_run_does_not_block_the_job(harness: Harness) -> None:
    run_with(harness, [valid_edit(), result_step("done")])

    assert job_state(harness) is not State.BLOCKED


# ---- M3: the tool set is fixed ---------------------------------------------------

HOST_COPY = """\
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, cfg["src"])

import grithstow.agents as agents
from grithstow.agents import AgentError, AgentSpec, ClaudeRunner, Vendor
from grithstow.worktrees import GitWorktrees

gw = GitWorktrees(
    Path(cfg["repo"]),
    project=cfg["project"],
    work_root=Path(cfg["work_root"]),
    base_ref=cfg["base_ref"],
    sync=lambda path: None,
    temp_roots=(),
)
wt = gw.start(cfg["project"], cfg["story"], tuple(cfg["touches"]))
runner = ClaudeRunner(
    gw,
    state_dir=Path(cfg["state_dir"]),
    forbidden_roots=(Path(cfg["forbidden"]),),
    program=cfg["launcher"],
    env=cfg["env"],
    clock=lambda: datetime(2026, 11, 25, 9, 0, tzinfo=UTC),
)
outcomes = []
for case in cfg["cases"]:
    Path(cfg["factory_yaml"]).write_text(case["yaml"], encoding="utf-8")
    spec = AgentSpec(
        vendor=Vendor.CLAUDE,
        role="builder" if case["mode"] == "edit" else "reviewer",
        tier="T3",
        model=cfg["model"],
        effort=None,
        timeout_s=120,
        mode=case["mode"],
        attempt=1,
    )
    try:
        result = runner.run(spec, wt, cfg["prompt"])
        outcomes.append({"name": case["name"], "outcome": "ran", "status": result.status.value})
    except AgentError as error:
        outcomes.append({"name": case["name"], "outcome": "refused", "message": str(error)})
print(json.dumps({"module": agents.__file__, "outcomes": outcomes}))
"""

FULL = ["Read", "Glob", "Grep", "Edit", "Write"]


def yaml_tools(tools: Sequence[object] | None) -> str:
    head = "work_root: S:/grithstow/work\nprojects: {}\n"
    if tools is None:
        return head
    return head + "claude_tools:\n" + "".join(f"  - {item}\n" for item in tools)


REFUSED_CASES: list[tuple[str, str, str]] = [
    ("bash-edit", yaml_tools([*FULL, "Bash"]), "edit"),
    ("bash-alone", yaml_tools(["Bash"]), "edit"),
    ("bash-read-only-filtered-out", yaml_tools([*FULL, "Bash"]), "read_only"),
    ("bash-with-pattern", yaml_tools(["Read", "'Bash(git:*)'"]), "edit"),
    ("webfetch", yaml_tools(["Read", "WebFetch"]), "edit"),
    ("websearch", yaml_tools(["Read", "WebSearch"]), "edit"),
    ("task", yaml_tools(["Read", "Task"]), "edit"),
    ("notebook-edit", yaml_tools(["Read", "NotebookEdit"]), "edit"),
    ("mcp-tool", yaml_tools(["Read", "mcp__server__tool"]), "edit"),
    ("powershell", yaml_tools(["Read", "PowerShell"]), "edit"),
    ("lowercase-name", yaml_tools(["read", "edit"]), "edit"),
    ("a-number", yaml_tools(["Read", "5"]), "edit"),
    ("empty-list", "claude_tools: []\n", "edit"),
    ("a-string", "claude_tools: Read,Edit\n", "edit"),
    ("key-missing", yaml_tools(None), "edit"),
    ("only-write-tools-in-read-only", yaml_tools(["Edit", "Write"]), "read_only"),
]

ACCEPTED_CASES: list[tuple[str, str, str]] = [
    ("fixed-edit", yaml_tools(FULL), "edit"),
    ("fixed-read-only", yaml_tools(FULL), "read_only"),
    ("read-tools-only-edit", yaml_tools(["Read", "Glob", "Grep"]), "edit"),
]


def test_tools_outside_the_fixed_set_in_config_are_refused(harness: Harness) -> None:
    copy = harness.root / "factory-copy"
    shutil.copytree(
        SRC / "grithstow",
        copy / "src" / "grithstow",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copyfile(AGENTS_MD, copy / "AGENTS.md")
    factory_yaml = copy / "config" / "factory.yaml"
    write(factory_yaml, yaml_tools(FULL))
    harness.worktree()
    harness.set_plan([result_step("ran")])
    cases = [*ACCEPTED_CASES, *REFUSED_CASES]
    config = {
        "src": str(copy / "src"),
        "repo": str(harness.repo),
        "work_root": str(harness.work_root),
        "state_dir": str(harness.state_dir),
        "launcher": str(harness.launcher),
        "forbidden": str(harness.forbidden),
        "project": PROJECT,
        "story": STORY,
        "touches": list(TOUCHES),
        "base_ref": BASE_REF,
        "model": MODEL,
        "prompt": PROMPT,
        "factory_yaml": str(factory_yaml),
        "env": base_env(),
        "cases": [
            {"name": name, "yaml": text, "mode": mode} for name, text, mode in cases
        ],
    }
    script = write(harness.root / "host-copy" / "host.py", HOST_COPY)
    config_path = write(harness.root / "host-copy" / "config.json", json.dumps(config))

    done = subprocess.run(
        [sys.executable, "-I", str(script), str(config_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=base_env(),
        timeout=420,
        check=False,
    )

    assert done.returncode == 0, done.stderr[-2000:]
    report = cast(dict[str, object], json.loads(done.stdout.strip().splitlines()[-1]))
    assert Path(str(report["module"])).is_relative_to(copy), "the copy was not imported"
    outcomes = {
        str(item["name"]): item
        for item in cast(list[dict[str, object]], report["outcomes"])
    }
    for name, _text, _mode in ACCEPTED_CASES:
        assert outcomes[name]["outcome"] == "ran", (name, outcomes[name])
    for name, _text, _mode in REFUSED_CASES:
        assert outcomes[name]["outcome"] == "refused", (name, outcomes[name])
    assert len(harness.calls()) == len(ACCEPTED_CASES), (
        "a refused case started the child"
    )


# ---- the argument list ----------------------------------------------------------


def test_the_real_config_gives_the_fixed_tool_set(harness: Harness) -> None:
    run_with(harness, [result_step("one")])
    argv = argv_of(harness.calls()[0])

    flag = "--allowedTools" if "--allowedTools" in argv else "--tools"
    tools = {item for item in value_after(argv, flag).split(",") if item}
    assert tools == FIXED_TOOLS


def test_a_read_only_run_has_no_write_tools_and_no_accept_edits(
    harness: Harness,
) -> None:
    run_with(harness, [result_step("reviewed")], mode="read_only", role="reviewer")
    argv = argv_of(harness.calls()[0])

    flag = "--allowedTools" if "--allowedTools" in argv else "--tools"
    tools = {item for item in value_after(argv, flag).split(",") if item}
    assert tools == READ_TOOLS
    assert "acceptEdits" not in argv
    assert "--permission-mode" not in argv
    assert not any("acceptedits" in arg.lower() for arg in argv)


def test_an_edit_run_accepts_edits_and_nothing_wider(harness: Harness) -> None:
    run_with(harness, [valid_edit(), result_step("done")])
    argv = argv_of(harness.calls()[0])

    assert value_after(argv, "--permission-mode") == "acceptEdits"
    assert "bypassPermissions" not in argv
    assert "--dangerously-skip-permissions" not in argv


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_settings_sources_are_empty_and_mcp_config_is_strict(
    harness: Harness, mode: Mode
) -> None:
    steps = [valid_edit(), result_step("x")] if mode == "edit" else [result_step("x")]
    run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
    )
    argv = argv_of(harness.calls()[0])

    assert value_after(argv, "--setting-sources") == ""
    assert "--strict-mcp-config" in argv
    assert argv.index("--strict-mcp-config") == argv.index("--setting-sources") + 2


# ---- the stdin payload ----------------------------------------------------------


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_stdin_holds_the_worker_brief_the_rules_and_the_ticket_in_order(
    harness: Harness, mode: Mode
) -> None:
    steps = [valid_edit(), result_step("x")] if mode == "edit" else [result_step("x")]
    run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
    )
    stdin = str(harness.calls()[0]["stdin"]).replace("\r\n", "\n")
    rules = AGENTS_MD.read_text(encoding="utf-8").replace("\r\n", "\n")

    assert "worker" in stdin
    assert rules.strip() in stdin
    assert PROMPT in stdin
    assert stdin.index("worker") < stdin.index(rules.strip()) < stdin.index(PROMPT)
    role = "builder" if mode == "edit" else "reviewer"
    assert role in stdin[: stdin.index(rules.strip())]
