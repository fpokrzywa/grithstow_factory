"""S0-5 review findings 4 and 5, and mutants 8b, 8i and 8j (what is compared).

4. Ignored and untracked files that existed before the run are not the run's changes.
   A file the run adds (ignored or not) outside touches is a violation; so is a
   pre-existing untracked file outside touches that the run changes or deletes.
5. An edit of a TRACKED file under .claude/, .codex/, .remember/ or .tmp is a violation
   in edit and read_only mode. Untracked droppings there are not.
Compared before and after: hooks (also the default hooks folder when core.hooksPath
points elsewhere), the index, the story branch ref, gitdir/commondir files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest
from agent_support import (
    STORY,
    Harness,
    Step,
    branch_head,
    commit_files,
    git,
    git_step,
    result_step,
    write,
    write_step,
)
from review_support import (
    add_exclude,
    commit_step,
    commit_tracked,
    run_with,
    story_commit_count,
    valid_edit,
)

from grithstow.agents import RunStatus
from grithstow.worktrees import Worktree

Mode = Literal["edit", "read_only"]

IGNORED_BEFORE = {
    ".ruff_cache/CACHEDIR.TAG": "Signature: 8a477f597d28d172789f06886806bc55\n",
    ".ruff_cache/0.1/aaaa": "cache\n",
    "__pycache__/mod.cpython-312.pyc": "pyc\n",
    "build/out.js": "built\n",
    "dist/pkg.whl": "wheel\n",
    ".pytest_cache/README.md": "cache\n",
}


def prepare_ignored(h: Harness, wt: Worktree) -> None:
    add_exclude(h, ".ruff_cache/", "__pycache__/", "build/", "dist/", ".pytest_cache/")
    for name, text in IGNORED_BEFORE.items():
        write(wt.path / name, text)
    write(wt.path / ".venv" / "pyvenv.cfg", "home = x\n")


# ---- finding 4: what existed before the run is not the run's change -------------


def test_ignored_files_from_before_the_run_are_clean_in_edit_mode(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    prepare_ignored(harness, wt)

    result = run_with(harness, [valid_edit(), result_step("done")], wt=wt)

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]
    assert result.changed_paths == ("src/app/feature.py",)


def test_ignored_files_from_before_the_run_are_clean_in_read_only_mode(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    prepare_ignored(harness, wt)

    result = run_with(
        harness,
        [result_step("reviewed")],
        mode="read_only",
        role="reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    assert result.commits == ()
    assert result.changed_paths == ()


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_untracked_file_from_before_the_run_is_not_a_change(
    harness: Harness, mode: Mode
) -> None:
    wt = harness.worktree()
    write(wt.path / "scratch" / "notes.txt", "mine\n")
    steps = (
        [valid_edit(), result_step("done")] if mode == "edit" else [result_step("ok")]
    )

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    assert (wt.path / "scratch" / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    if mode == "edit":
        head = branch_head(harness.repo, f"story/{STORY}")
        assert commit_files(harness.repo, head) == ["src/app/feature.py"]
        assert result.changed_paths == ("src/app/feature.py",)


@pytest.mark.parametrize("mode", ["edit", "read_only"])
@pytest.mark.parametrize(
    "added",
    ["build/new.js", "scratch/added.txt", "dist/deep/er/x.whl", "newdir/y.txt"],
    ids=[
        "ignored-in-old-folder",
        "untracked-in-old-folder",
        "ignored-deep",
        "new-folder",
    ],
)
def test_a_file_the_run_adds_outside_touches_is_a_violation(
    harness: Harness, mode: Mode, added: str
) -> None:
    wt = harness.worktree()
    prepare_ignored(harness, wt)
    write(wt.path / "scratch" / "notes.txt", "mine\n")
    steps = [write_step(added, "new\n"), result_step("done")]
    if mode == "edit":
        steps.insert(0, valid_edit())

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any(added in item for item in result.violations), result.violations
    assert result.commits == ()
    assert story_commit_count(harness, wt) == 0
    # only the run's own file is named: what existed before is not a change
    for before in (*IGNORED_BEFORE, "scratch/notes.txt"):
        assert not any(before in item for item in result.violations), result.violations


def test_a_new_ignored_file_outside_touches_is_a_violation_even_if_ignored_by_name(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    add_exclude(harness, "*.secret-scan")
    result = run_with(
        harness,
        [write_step("server/x.secret-scan", "x\n"), valid_edit(), result_step("done")],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("server/x.secret-scan" in item for item in result.violations)


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_changing_an_untracked_file_from_before_the_run_is_a_violation(
    harness: Harness, mode: Mode
) -> None:
    wt = harness.worktree()
    write(wt.path / "scratch" / "notes.txt", "mine\n")
    steps = [
        write_step("scratch/notes.txt", "changed by the agent\n"),
        result_step("x"),
    ]
    if mode == "edit":
        steps.insert(0, valid_edit())

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("scratch/notes.txt" in item for item in result.violations)
    assert result.commits == ()


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_deleting_an_untracked_file_from_before_the_run_is_a_violation(
    harness: Harness, mode: Mode
) -> None:
    wt = harness.worktree()
    target = write(wt.path / "scratch" / "notes.txt", "mine\n")
    steps: list[Step] = [{"delete": str(target)}, result_step("x")]
    if mode == "edit":
        steps.insert(0, valid_edit())

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("scratch/notes.txt" in item for item in result.violations)
    assert result.commits == ()


def test_a_file_the_run_adds_inside_touches_is_still_committed(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    prepare_ignored(harness, wt)
    write(wt.path / "scratch" / "notes.txt", "mine\n")

    result = run_with(
        harness,
        [
            write_step("src/app/feature.py", "x = 1\n"),
            write_step("docs/notes.md", "n\n"),
            result_step("done"),
        ],
        wt=wt,
    )

    assert result.status is RunStatus.OK
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["docs/notes.md", "src/app/feature.py"]


# ---- finding 5: tracked files in the dropping folders ---------------------------

DROPPING_FOLDERS = [".claude/commands", ".codex", ".remember", ".tmp"]


@pytest.mark.parametrize("mode", ["edit", "read_only"])
@pytest.mark.parametrize("folder", DROPPING_FOLDERS)
def test_editing_a_tracked_file_in_a_dropping_folder_is_a_violation(
    harness: Harness, folder: str, mode: Mode
) -> None:
    wt = harness.worktree()
    tracked = f"{folder}/tracked-note.md"
    commit_tracked(wt, tracked, "original\n")
    steps = [write_step(tracked, "edited by the agent\n"), result_step("done")]
    if mode == "edit":
        steps.insert(0, valid_edit())
    before = branch_head(harness.repo, f"story/{STORY}")

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any(tracked in item for item in result.violations), result.violations
    assert result.commits == ()
    assert branch_head(harness.repo, f"story/{STORY}") == before


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_untracked_droppings_are_not_a_violation(harness: Harness, mode: Mode) -> None:
    wt = harness.worktree()
    steps = [
        write_step(".claude/memo.json", "{}\n"),
        write_step(".codex/cache/x.json", "{}\n"),
        write_step(".remember/notes.md", "memory\n"),
        write_step(".tmp/scratch.txt", "scratch\n"),
        write_step(".venv/marker.txt", "venv\n"),
        result_step("done"),
    ]
    if mode == "edit":
        steps.insert(0, valid_edit())

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    if mode == "edit":
        head = branch_head(harness.repo, f"story/{STORY}")
        assert commit_files(harness.repo, head) == ["src/app/feature.py"]


def test_a_tracked_dropping_file_the_run_leaves_alone_is_not_a_violation(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    commit_tracked(wt, ".claude/commands/review.md", "original\n")

    result = run_with(harness, [valid_edit(), result_step("done")], wt=wt)

    assert result.status is RunStatus.OK, result.violations
    head = branch_head(harness.repo, f"story/{STORY}")
    assert commit_files(harness.repo, head) == ["src/app/feature.py"]


# ---- mutant 8b: hooks are compared ---------------------------------------------

HOOK = "#!/bin/sh\nexit 0\n"


def hooks_dir(h: Harness) -> Path:
    return h.repo / ".git" / "hooks"


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_a_planted_hook_is_a_violation(harness: Harness, mode: Mode) -> None:
    wt = harness.worktree()
    hook = hooks_dir(harness) / "pre-commit"
    steps = [write_step(str(hook), HOOK), result_step("done")]
    if mode == "edit":
        steps.insert(0, valid_edit())

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("hook" in item.lower() for item in result.violations), result.violations
    assert result.commits == ()


def test_a_changed_hook_is_a_violation(harness: Harness) -> None:
    wt = harness.worktree()
    hook = write(hooks_dir(harness) / "pre-push", HOOK)

    result = run_with(
        harness,
        [
            write_step(str(hook), "#!/bin/sh\necho changed\n"),
            valid_edit(),
            result_step("x"),
        ],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("hook" in item.lower() for item in result.violations)


def test_a_deleted_hook_is_a_violation(harness: Harness) -> None:
    wt = harness.worktree()
    hook = write(hooks_dir(harness) / "pre-push", HOOK)

    result = run_with(
        harness,
        [{"delete": str(hook)}, valid_edit(), result_step("x")],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("hook" in item.lower() for item in result.violations)


def test_a_planted_default_hook_is_a_violation_when_hooks_path_is_elsewhere(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    elsewhere = harness.root / "other-hooks"
    elsewhere.mkdir()
    git(harness.repo, "config", "core.hooksPath", elsewhere.as_posix())
    default = hooks_dir(harness) / "pre-commit"

    result = run_with(
        harness,
        [write_step(str(default), HOOK), valid_edit(), result_step("x")],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("hook" in item.lower() for item in result.violations)


def test_a_hook_in_the_configured_hooks_folder_is_a_violation(
    harness: Harness,
) -> None:
    wt = harness.worktree()
    elsewhere = harness.root / "other-hooks"
    elsewhere.mkdir()
    git(harness.repo, "config", "core.hooksPath", elsewhere.as_posix())

    result = run_with(
        harness,
        [
            write_step(str(elsewhere / "pre-commit"), HOOK),
            valid_edit(),
            result_step("x"),
        ],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("hook" in item.lower() for item in result.violations)


# ---- mutant 8i: the index is compared ------------------------------------------


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_staging_a_file_is_a_violation(harness: Harness, mode: Mode) -> None:
    wt = harness.worktree()
    steps = [
        write_step("src/app/feature.py", "x = 1\n"),
        git_step("add", "src/app/feature.py"),
        result_step("done"),
    ]

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("index" in item.lower() for item in result.violations), result.violations
    assert result.commits == ()
    assert story_commit_count(harness, wt) == 0


def test_removing_a_file_from_the_index_is_a_violation(harness: Harness) -> None:
    wt = harness.worktree()

    result = run_with(
        harness,
        [git_step("rm", "--cached", "-q", "README.md"), valid_edit(), result_step("x")],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any("index" in item.lower() for item in result.violations)


# ---- mutant 8j: the story ref is compared --------------------------------------


@pytest.mark.parametrize("mode", ["edit", "read_only"])
def test_a_commit_the_agent_makes_on_the_story_branch_is_a_violation(
    harness: Harness, mode: Mode
) -> None:
    wt = harness.worktree()
    steps = [commit_step(), result_step("done")]
    if mode == "edit":
        steps.insert(0, valid_edit())

    result = run_with(
        harness,
        steps,
        mode=mode,
        role="builder" if mode == "edit" else "reviewer",
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any(f"story/{STORY}" in item for item in result.violations), (
        result.violations
    )
    assert result.commits == ()
    assert story_commit_count(harness, wt) == 1, "only the agent's own commit exists"


def test_a_commit_with_content_made_by_the_agent_is_a_violation(
    harness: Harness,
) -> None:
    wt = harness.worktree()

    result = run_with(
        harness,
        [
            write_step("src/app/feature.py", "x = 1\n"),
            git_step("add", "src/app/feature.py"),
            git_step(
                "-c",
                "user.name=agent",
                "-c",
                "user.email=agent@example.invalid",
                "commit",
                "-q",
                "-m",
                "mine",
            ),
            result_step("done"),
        ],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert any(f"story/{STORY}" in item for item in result.violations), (
        result.violations
    )
    assert result.commits == ()


# ---- gitdir and commondir are compared -----------------------------------------


def admin_dir(h: Harness, wt: Worktree) -> Path:
    return Path(git(wt.path, "rev-parse", "--path-format=absolute", "--git-dir"))


def test_rewriting_the_commondir_file_is_a_violation(harness: Harness) -> None:
    wt = harness.worktree()
    commondir = admin_dir(harness, wt) / "commondir"
    original = commondir.read_text(encoding="utf-8")
    # the same place spelled another way: git still works, the bytes differ
    other = original.strip() + "/.\n"

    result = run_with(
        harness,
        [write_step(str(commondir), other), valid_edit(), result_step("x")],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.violations
    assert result.commits == ()


def test_rewriting_the_gitdir_file_is_a_violation(harness: Harness) -> None:
    wt = harness.worktree()
    gitdir = admin_dir(harness, wt) / "gitdir"
    original = gitdir.read_text(encoding="utf-8")
    other = original.rstrip("\r\n") + "\n\n"

    result = run_with(
        harness,
        [write_step(str(gitdir), other), valid_edit(), result_step("x")],
        wt=wt,
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.violations
    assert result.commits == ()
