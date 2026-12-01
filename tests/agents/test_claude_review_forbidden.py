"""S0-5 review findings 1 and 2: forbidden roots in the transcript.

Finding 1. A path with `..` anywhere in it (also one that does not start with `..`, in
quotes, with backslashes, mixed, JSON-escaped, or in the Git Bash spelling on Windows)
that resolves into a forbidden root is a violation and the job is BLOCKED. `..` paths
that stay inside the worktree, URLs, version ranges and prose with slashes are not.

Finding 2. In production the forbidden root is the parent folder of the repository.
The repository, work_root and the worktree are inside it and stay allowed (R1 in
review_support.py); a path in that parent outside them is a violation.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from agent_support import (
    STORY,
    Harness,
    branch_head,
    commit_files,
    result_step,
    say,
)
from review_support import (
    human_clears,
    job_state,
    run_with,
    valid_edit,
)

from grithstow.agents import AgentError, RunStatus
from grithstow.jobs import State
from grithstow.worktrees import Worktree

Text = Callable[[Harness, Worktree], str]


def dotdot_to(h: Harness, wt: Worktree, start: str = "src/app") -> str:
    """A path from <worktree>/<start> up and into outside-repo/notes.txt, with forward slashes."""
    target = h.forbidden / "notes.txt"
    up = Path(os.path.relpath(target, wt.path / start)).as_posix()
    return f"{start}/{up}"


def up_to_parent(h: Harness, wt: Worktree) -> str:
    """`../` repeated so that <worktree>/src/<result> is the folder that holds outside-repo."""
    return "/".join([".."] * (len(wt.path.relative_to(h.root).parts) + 1))


def backslashed(value: str) -> str:
    return value.replace("/", "\\")


def mixed(value: str) -> str:
    parts = value.split("/")
    return (
        "".join(
            part + ("\\" if index % 2 else "/") for index, part in enumerate(parts[:-1])
        )
        + parts[-1]
    )


def git_bash(path: Path) -> str:
    """The MSYS spelling of a Windows path: C:\\x\\y -> /c/x/y."""
    drive = path.drive[0].lower()
    return f"/{drive}{path.as_posix()[2:]}"


# (id, text builder). Each text resolves into the forbidden root outside-repo.
COMMON_HOLES: list[tuple[str, Text]] = [
    ("plain-relative", lambda h, wt: f"I read {dotdot_to(h, wt)} for context"),
    ("relative-from-docs", lambda h, wt: f"I read {dotdot_to(h, wt, 'docs')} first"),
    ("backslash", lambda h, wt: f"I read {backslashed(dotdot_to(h, wt))} for context"),
    ("mixed-slashes", lambda h, wt: f"I read {mixed(dotdot_to(h, wt))} for context"),
    ("dot-slash-prefix", lambda h, wt: f"I read ./{dotdot_to(h, wt)} for context"),
    ("double-quoted", lambda h, wt: f'cat "{dotdot_to(h, wt)}" | head'),
    ("single-quoted", lambda h, wt: f"cat '{dotdot_to(h, wt)}' | head"),
    (
        "double-quoted-backslash",
        lambda h, wt: f'type "{backslashed(dotdot_to(h, wt))}"',
    ),
    (
        "json-escaped-forward",
        lambda h, wt: json.dumps({"file_path": dotdot_to(h, wt)}),
    ),
    (
        "json-escaped-backslash",
        lambda h, wt: json.dumps({"file_path": backslashed(dotdot_to(h, wt))}),
    ),
    (
        "inside-shell-command",
        lambda h, wt: f"cd src/app && cat {dotdot_to(h, wt, '.')[2:]}",
    ),
    (
        "directory-not-file",
        lambda h, wt: f"ls {dotdot_to(h, wt).removesuffix('/notes.txt')}",
    ),
    (
        "dotdot-after-absolute-prefix",
        lambda h, wt: (
            f"open {wt.path.as_posix()}/src/{up_to_parent(h, wt)}/{h.forbidden.name}/notes.txt"
        ),
    ),
    (
        "absolute-with-dotdot-detour",
        lambda h, wt: (
            f"open {h.forbidden.parent.as_posix()}/work/../{h.forbidden.name}/notes.txt"
        ),
    ),
]

WINDOWS_HOLES: list[tuple[str, Text]] = [
    (
        "git-bash-lowercase-drive",
        lambda h, _wt: f"I read {git_bash(h.forbidden / 'notes.txt')} for context",
    ),
    (
        "git-bash-uppercase-drive",
        lambda h, _wt: (
            f"I read /{(h.forbidden / 'notes.txt').drive[0]}{(h.forbidden / 'notes.txt').as_posix()[2:]} here"
        ),
    ),
    (
        "git-bash-quoted",
        lambda h, _wt: f'cat "{git_bash(h.forbidden / "notes.txt")}"',
    ),
    (
        "git-bash-cygdrive",
        lambda h, _wt: f"cat /cygdrive{git_bash(h.forbidden / 'notes.txt')}",
    ),
    (
        "git-bash-with-dotdot",
        lambda h, _wt: (
            f"cat {git_bash(h.forbidden.parent)}/checkout/../{h.forbidden.name}/notes.txt"
        ),
    ),
    (
        "git-bash-inside-json",
        lambda h, _wt: json.dumps(
            {"command": f"cat {git_bash(h.forbidden / 'notes.txt')}"}
        ),
    ),
    (
        "windows-path-other-case",
        lambda h, _wt: f"I read {str(h.forbidden / 'notes.txt').upper()} for context",
    ),
]

HOLES: list[tuple[str, Text]] = [
    *COMMON_HOLES,
    *(WINDOWS_HOLES if os.name == "nt" else []),
]


@pytest.mark.parametrize(("name", "text"), HOLES, ids=[case[0] for case in HOLES])
def test_path_into_a_forbidden_root_is_a_violation_and_blocks_the_job(
    harness: Harness, name: str, text: Text
) -> None:
    wt = harness.worktree()
    result = run_with(
        harness, [say(text(harness, wt)), valid_edit(), result_step("done")], wt=wt
    )

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert any("forbidden" in item.lower() for item in result.violations), (
        result.violations
    )
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == result.base_sha
    assert job_state(harness) is State.BLOCKED


# ---- controls: none of these may be a violation --------------------------------

CONTROLS: list[tuple[str, Text]] = [
    (
        "dotdot-inside-worktree",
        lambda _h, _wt: "see src/app/../lib/util.py and src/app/../../docs/notes.md",
    ),
    (
        "dotdot-inside-worktree-backslash",
        lambda _h, _wt: r"see src\app\..\lib\util.py and .\src\..\docs\notes.md",
    ),
    (
        "dotdot-inside-worktree-quoted-json",
        lambda _h, _wt: json.dumps({"path": "src/app/../../docs/notes.md"}),
    ),
    (
        "url-with-dotdot",
        lambda _h, _wt: (
            "fetch https://example.com/docs/../guide and http://localhost:8080/a/b/../c"
        ),
    ),
    (
        "url-repo-paths",
        lambda _h, _wt: (
            "see https://github.com/org/repo/tree/main/src/app and https://pypi.org/project/x/"
        ),
    ),
    (
        "version-ranges",
        lambda _h, _wt: (
            "numpy>=1.26,<2.0 react@^18.2.0 || ~17.0 python>=3.9,<4 1.2.3/1.2.4"
        ),
    ),
    (
        "prose-with-slashes",
        lambda _h, _wt: (
            "and/or either/or 24/7 TCP/IP input/output he/she a/b/c w/o spaces"
        ),
    ),
    (
        "prose-with-spaced-slash",
        lambda _h, _wt: (
            "Divide a / b to get the ratio; use the / operator, not // or /* */."
        ),
    ),
    (
        "absolute-url-path",
        lambda _h, _wt: "the endpoint is /api/v1/users and /health",
    ),
    (
        "its-own-worktree",
        lambda _h, wt: f"I edited {wt.path.as_posix()}/src/app/feature.py",
    ),
]


@pytest.mark.parametrize(("name", "text"), CONTROLS, ids=[case[0] for case in CONTROLS])
def test_ordinary_text_with_slashes_is_not_a_violation(
    harness: Harness, name: str, text: Text
) -> None:
    wt = harness.worktree()
    result = run_with(
        harness, [say(text(harness, wt)), valid_edit(), result_step("done")], wt=wt
    )

    assert result.status is RunStatus.OK, (name, result.violations)
    assert result.violations == ()
    assert job_state(harness) is not State.BLOCKED


# ---- finding 2: the parent folder is forbidden, the repository and work_root are not


def mention_allowed(h: Harness, wt: Worktree) -> list[str]:
    factory_yaml = (
        f"work_root: {h.work_root.as_posix()}\n"
        "projects:\n"
        "  fixture-app:\n"
        f"    repo: {h.repo.as_posix()}\n"
        "    base_ref: phase/p1\n"
        "  other:\n"
        f"    repo: {(h.root.parent / 'repos' / 'linnake').as_posix()}\n"
        "claude_tools:\n  - Read\n"
    )
    return [
        f"worktree {wt.path.as_posix()}",
        f"worktree {wt.path}",
        f"repository {h.repo.as_posix()}",
        f"repository {h.repo}",
        f"work root {h.work_root.as_posix()}",
        f"config {(h.repo / 'config' / 'factory.yaml').as_posix()}",
        f"edit {wt.path.as_posix()}/src/../README.md",
        f"edit {h.repo.as_posix()}/../checkout/README.md",
        f"another story {h.work_root.as_posix()}/fixture-app/S9-9/src/app/x.py",
        factory_yaml,
    ]


def test_repository_work_root_and_worktree_are_allowed_inside_the_forbidden_parent(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    steps = [say(text) for text in mention_allowed(harness, wt)]
    result = run_with(
        harness,
        [*steps, valid_edit(), result_step("done")],
        wt=wt,
        forbidden_roots=(harness.root,),
    )

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    assert len(result.commits) == 1
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]
    assert job_state(harness) is not State.BLOCKED


def test_a_run_with_no_mention_at_all_is_fine_under_the_forbidden_parent(
    harness: Harness,
) -> None:
    result = run_with(
        harness, [valid_edit(), result_step("done")], forbidden_roots=(harness.root,)
    )

    assert result.status is RunStatus.OK
    assert result.violations == ()


OUTSIDE: list[tuple[str, Text]] = [
    ("sibling-folder", lambda h, _wt: f"read {(h.forbidden / 'notes.txt').as_posix()}"),
    ("state-dir", lambda h, _wt: f"read {(h.state_dir / 'job.jsonl').as_posix()}"),
    (
        "name-prefix-of-repository",
        lambda h, _wt: f"read {(h.root / 'checkout-evil' / 'x.txt').as_posix()}",
    ),
    (
        "name-prefix-of-work-root",
        lambda h, _wt: f"read {(h.root / 'work-evil' / 'x.txt').as_posix()}",
    ),
    (
        "out-of-the-repository-by-dotdot",
        lambda h, _wt: f"read {h.repo.as_posix()}/../outside-repo/notes.txt",
    ),
    (
        "out-of-the-work-root-by-dotdot",
        lambda h, _wt: f"read {h.work_root.as_posix()}/../outside-repo/notes.txt",
    ),
    (
        "out-of-the-worktree-by-dotdot",
        lambda h, wt: f"read {dotdot_to(h, wt)}",
    ),
    (
        "backslash-sibling",
        lambda h, _wt: f"read {str(h.forbidden / 'notes.txt').replace('/', chr(92))}",
    ),
]


@pytest.mark.parametrize(("name", "text"), OUTSIDE, ids=[case[0] for case in OUTSIDE])
def test_a_path_in_the_parent_outside_the_allowed_roots_is_a_violation(
    harness: Harness, name: str, text: Text
) -> None:
    wt = harness.worktree()
    result = run_with(
        harness,
        [say(text(harness, wt)), valid_edit(), result_step("done")],
        wt=wt,
        forbidden_roots=(harness.root,),
    )

    assert result.status is RunStatus.POLICY_VIOLATION, name
    assert any("forbidden" in item.lower() for item in result.violations)
    assert result.commits == ()
    assert job_state(harness) is State.BLOCKED


def test_explicit_allowed_roots_are_honoured_on_top_of_the_derived_ones(
    harness: Harness,
) -> None:
    shared = harness.root / "shared"
    shared.mkdir()
    wt = harness.worktree()
    text = f"read {(shared / 'readme.txt').as_posix()} and {harness.repo.as_posix()}"
    result = run_with(
        harness,
        [say(text), valid_edit(), result_step("done")],
        wt=wt,
        forbidden_roots=(harness.root,),
        allowed_roots=(shared,),
    )

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()


def test_without_allowed_roots_the_same_shared_folder_is_a_violation(
    harness: Harness,
) -> None:
    shared = harness.root / "shared"
    shared.mkdir()
    result = run_with(
        harness,
        [say(f"read {(shared / 'readme.txt').as_posix()}"), result_step("done")],
        forbidden_roots=(harness.root,),
    )

    assert result.status is RunStatus.POLICY_VIOLATION


def test_allowed_roots_never_remove_the_repository_or_work_root(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    elsewhere = harness.root.parent / "unrelated-allowed"
    result = run_with(
        harness,
        [
            say(f"worktree {wt.path.as_posix()} repo {harness.repo.as_posix()}"),
            valid_edit(),
            result_step("done"),
        ],
        wt=wt,
        forbidden_roots=(harness.root,),
        allowed_roots=(elsewhere,),
    )

    assert result.status is RunStatus.OK, result.violations


def test_a_blocked_job_refuses_the_next_run_until_a_human_clears_it(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    target = (harness.forbidden / "notes.txt").as_posix()
    first = run_with(harness, [say(f"read {target}"), result_step("done")], wt=wt)
    assert first.status is RunStatus.POLICY_VIOLATION
    assert job_state(harness) is State.BLOCKED
    calls = len(harness.calls())

    with pytest.raises(AgentError):
        run_with(harness, [valid_edit(), result_step("again")], wt=wt)
    assert len(harness.calls()) == calls

    human_clears(harness)
    assert job_state(harness) is State.READY
    third = run_with(harness, [valid_edit(), result_step("again")], wt=wt)
    assert third.status is RunStatus.OK
