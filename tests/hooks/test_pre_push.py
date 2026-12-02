"""S0-1 criterion 4: the pre-push guard, exercised with real `git push` to a local bare remote.

The guard is copied into the clone's .git/hooks/ (the installer is not part of the
contract, so the test does what it does). Refused pushes must leave the remote
unchanged; story and phase branches must go through.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from repo_support import PRE_PUSH_HOOK, Repo, git

REFUSED_PUSHES: tuple[tuple[str, ...], ...] = (
    ("origin", "main"),
    ("origin", "HEAD:main"),
    ("origin", "+HEAD:main"),
    ("origin", "HEAD:refs/heads/main"),
    ("origin", ":main"),
    ("origin", "--all"),
    ("origin", "--mirror"),
    ("origin", "v0.1"),
    ("origin", "--tags"),
    ("origin", "HEAD:refs/heads/feature/x"),
    ("origin", ":story/S0-1"),
)

ACCEPTED_REFS: tuple[str, ...] = ("story/S0-1", "story/V0-12", "phase/p1", "phase/p3")


def remote_refs(remote: Path) -> dict[str, str]:
    listing = git(remote, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    refs: dict[str, str] = {}
    for line in listing.splitlines():
        name, sha = line.split(" ", 1)
        refs[name] = sha
    return refs


@pytest.fixture
def guarded_clone(tmp_path: Path) -> tuple[Repo, Path]:
    """A clone whose local main is one commit ahead of the bare remote's main."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    clone_path = tmp_path / "clone"
    git(tmp_path, "init", "-q", "-b", "main", str(clone_path))
    clone = Repo(clone_path)
    git(clone_path, "config", "core.autocrlf", "false")
    clone.write("a.txt", "a\n")
    clone.commit("A")
    git(clone_path, "remote", "add", "origin", str(remote))
    git(clone_path, "push", "-q", "origin", "main", "main:refs/heads/story/S0-1")
    clone.write("b.txt", "b\n")
    clone.commit("B")
    git(clone_path, "branch", "story/S0-1")
    git(clone_path, "branch", "phase/p1")
    git(clone_path, "tag", "v0.1")
    if PRE_PUSH_HOOK.is_file():
        hook = clone_path / ".git" / "hooks" / "pre-push"
        shutil.copyfile(PRE_PUSH_HOOK, hook)
        os.chmod(hook, 0o755)
    return clone, remote


@pytest.mark.parametrize("args", REFUSED_PUSHES, ids=lambda args: " ".join(args))
def test_refused_push_leaves_remote_unchanged(
    guarded_clone: tuple[Repo, Path], args: tuple[str, ...]
) -> None:
    assert PRE_PUSH_HOOK.is_file(), "tools/hooks/pre-push is not built yet"
    clone, remote = guarded_clone
    before = remote_refs(remote)
    assert "refs/heads/main" in before, "fixture must seed main on the remote"

    proc = git(clone.path, "push", *args, check=False)

    assert proc.returncode != 0, f"push {args} was accepted\n{proc.stdout}{proc.stderr}"
    assert remote_refs(remote) == before


@pytest.mark.parametrize("ref", ACCEPTED_REFS)
def test_story_and_phase_branches_are_accepted(
    guarded_clone: tuple[Repo, Path], ref: str
) -> None:
    assert PRE_PUSH_HOOK.is_file(), "tools/hooks/pre-push is not built yet"
    clone, remote = guarded_clone
    local_head = clone.head()

    proc = git(clone.path, "push", "origin", f"HEAD:refs/heads/{ref}", check=False)

    assert proc.returncode == 0, proc.stderr
    refs = remote_refs(remote)
    assert refs.get(f"refs/heads/{ref}") == local_head
    assert refs["refs/heads/main"] != local_head, "main must not have moved"
