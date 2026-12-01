"""S0-4 criterion 6: commit stages only the given paths, inside the worktree's touches.

Acceptance: commit stages only the given paths; each must be inside touches (a trailing
"/" names a folder, anything else names one file). Tool droppings (.remember/, .claude/,
.codex/, .tmp/, .venv/) are never staged, even when touches name them. A path outside
touches, a path with "..", or an absolute path outside the worktree is refused, and so
is a commit with nothing changed or with HEAD off story/<id>. Refused commits create no
commit and leave the index alone. The commit returns the new sha, keeps the message, and
takes its author from the repo config.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest
from worktree_support import (
    REPO_AUTHOR_EMAIL,
    REPO_AUTHOR_NAME,
    Env,
    changed_files,
    commit_file,
    git,
    head_sha,
    staged_paths,
    status_entries,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError

SHA = re.compile(r"[0-9a-f]{40}")


def started_with_edits(env: Env) -> Worktree:
    wt = env.start()
    write(wt.path / "src" / "app" / "a.py", "a = 1\n")
    write(wt.path / "src" / "app" / "sub" / "b.py", "b = 2\n")
    write(wt.path / "docs" / "notes.md", "notes\n")
    write(wt.path / "other" / "c.txt", "outside touches\n")
    return wt


def assert_nothing_committed_or_staged(path: Path, head_before: str) -> None:
    assert head_sha(path) == head_before
    assert staged_paths(path) == ""


def test_commit_stages_only_the_given_folder_and_returns_the_new_sha(env: Env) -> None:
    wt = started_with_edits(env)

    sha = env.gw().commit(wt, "S0-4: add the app", ("src/app/",))

    assert SHA.fullmatch(sha), sha
    assert sha == head_sha(wt.path)
    assert sha != env.checkout.base_sha
    assert changed_files(wt.path, sha) == ["src/app/a.py", "src/app/sub/b.py"]
    assert status_entries(wt.path) == {
        "docs/notes.md": "??",
        "other/c.txt": "??",
    }


def test_commit_stages_only_the_given_file(env: Env) -> None:
    wt = started_with_edits(env)

    sha = env.gw().commit(wt, "S0-4: notes", ("docs/notes.md",))

    assert changed_files(wt.path, sha) == ["docs/notes.md"]
    assert status_entries(wt.path) == {
        "src/app/a.py": "??",
        "src/app/sub/b.py": "??",
        "other/c.txt": "??",
    }


def test_commit_keeps_the_message_exactly(env: Env) -> None:
    wt = started_with_edits(env)
    message = "S0-4: add the app\n\nBody line one.\nBody line two."

    env.gw().commit(wt, message, ("src/app/",))

    assert git(wt.path, "log", "-1", "--format=%B") == message


def test_commit_takes_its_author_from_the_repo_config(env: Env) -> None:
    wt = started_with_edits(env)

    env.gw().commit(wt, "S0-4: add the app", ("src/app/",))

    assert (
        git(wt.path, "log", "-1", "--format=%an <%ae>")
        == f"{REPO_AUTHOR_NAME} <{REPO_AUTHOR_EMAIL}>"
    )


def test_commit_never_stages_tool_droppings_nested_inside_a_touched_folder(
    env: Env,
) -> None:
    wt = started_with_edits(env)
    write(wt.path / "src" / "app" / ".remember" / "state.json", "{}\n")
    write(wt.path / "src" / "app" / ".claude" / "settings.json", "{}\n")
    write(wt.path / "src" / "app" / ".codex" / "config.toml", "x = 1\n")
    write(wt.path / "src" / "app" / ".venv" / "pyvenv.cfg", "home = x\n")
    write(wt.path / "src" / "app" / ".tmp" / "scratch.bin", "x\n")

    sha = env.gw().commit(wt, "S0-4: add the app", ("src/app/",))

    assert changed_files(wt.path, sha) == ["src/app/a.py", "src/app/sub/b.py"]


@pytest.mark.parametrize(
    "path",
    [
        ".remember/state.json",
        ".claude/settings.json",
        ".codex/config.toml",
        ".tmp/x.bin",
        ".venv/pyvenv.cfg",
        "src/app/.remember/state.json",
    ],
)
def test_commit_refuses_tool_droppings_even_when_touches_name_them(
    env: Env, path: str
) -> None:
    wt = dataclasses.replace(
        started_with_edits(env),
        touches=("src/app/", ".remember/", ".claude/", ".codex/", ".tmp/", ".venv/"),
    )
    write(wt.path / path, "x\n")
    head_before = head_sha(wt.path)

    with pytest.raises(WorktreeError):
        env.gw().commit(wt, "S0-4: droppings", (path,))

    assert_nothing_committed_or_staged(wt.path, head_before)


@pytest.mark.parametrize(
    "path",
    [
        "other/c.txt",
        "README.md",
        "src/app/../../other/c.txt",
        "../outside.txt",
    ],
)
def test_commit_refuses_paths_outside_touches_or_with_dotdot(
    env: Env, path: str
) -> None:
    wt = started_with_edits(env)
    head_before = head_sha(wt.path)

    with pytest.raises(WorktreeError):
        env.gw().commit(wt, "S0-4: outside", (path,))

    assert_nothing_committed_or_staged(wt.path, head_before)
    assert status_entries(wt.path)["other/c.txt"] == "??"


def test_commit_refuses_an_absolute_path_outside_the_worktree(env: Env) -> None:
    wt = started_with_edits(env)
    outside = write(env.repo.parent / "outside.txt", "x\n")
    head_before = head_sha(wt.path)

    with pytest.raises(WorktreeError):
        env.gw().commit(wt, "S0-4: absolute", (outside.as_posix(),))

    assert_nothing_committed_or_staged(wt.path, head_before)


def test_commit_refuses_when_nothing_under_the_paths_changed(env: Env) -> None:
    wt = started_with_edits(env)
    env.gw().commit(wt, "S0-4: first", ("src/app/",))
    head_before = head_sha(wt.path)

    with pytest.raises(WorktreeError):
        env.gw().commit(wt, "S0-4: second", ("src/app/",))

    assert_nothing_committed_or_staged(wt.path, head_before)
    assert status_entries(wt.path)["docs/notes.md"] == "??"


def test_commit_refuses_when_head_is_not_the_story_branch(env: Env) -> None:
    wt = started_with_edits(env)
    git(wt.path, "checkout", "-q", "-b", "side")
    head_before = head_sha(wt.path)

    with pytest.raises(WorktreeError):
        env.gw().commit(wt, "S0-4: wrong branch", ("src/app/",))

    assert_nothing_committed_or_staged(wt.path, head_before)


def test_commit_refuses_a_detached_head(env: Env) -> None:
    wt = started_with_edits(env)
    git(wt.path, "checkout", "-q", "--detach")
    head_before = head_sha(wt.path)

    with pytest.raises(WorktreeError):
        env.gw().commit(wt, "S0-4: detached", ("src/app/",))

    assert_nothing_committed_or_staged(wt.path, head_before)


def test_a_later_commit_has_the_earlier_story_commit_as_parent_and_only_the_new_edit(
    env: Env,
) -> None:
    # An earlier commit on the story branch, then a commit of a later edit: the later
    # commit's parent is the earlier one, and it contains only the later edit.
    wt = env.start()
    first = commit_file(wt.path, "src/app/first.py", "first = 1\n", "S0-4: first")
    write(wt.path / "src" / "app" / "second.py", "second = 2\n")

    second = env.gw().commit(wt, "S0-4: second", ("src/app/",))

    assert git(wt.path, "rev-parse", "HEAD^") == first
    assert changed_files(wt.path, second) == ["src/app/second.py"]
