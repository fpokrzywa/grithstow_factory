"""Shared checks for the S0-4 review-finding tests (not a test module).

Everything a test touches lives in pytest's tmp_path: the victim folders, the processes'
working folders, the links and the held files. Nothing in here deletes anything. The
only destructive actions in these tests are the ones the code under test takes, and
the victim folder exists to prove that none of them reaches outside the worktree.

Assumptions (the orchestrator logs these in DECISIONS.md):
G1. A story's worktree is work_root/<project>/<story id> (the contract's own shape);
    only the killed-start and interrupted-removal tests compute that path by hand.
G2. The deadline for a finish that has to wait is 10 s; the contract retries for
    about 3 s.
G3. A refused finish leaves the folder whole and registered, and the next start returns
    an equal Worktree for the same story.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest
from worktree_support import (
    Env,
    branch_exists,
    git,
    git_raw,
    head_sha,
    ref_sha,
    registered,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError

DEADLINE = 10.0
OTHER_STORY = "S0-5"


def base_python() -> Path:
    """The interpreter itself, not a venv launcher that starts it as a child."""
    return Path(cast(str, getattr(sys, "_base_executable", sys.executable)))


def make_victim(root: Path) -> Path:
    """A folder with a subfolder, made by the test, which nothing may touch."""
    victim = root / "victim"
    write(victim / "a.txt", "a\n")
    write(victim / "sub" / "b.txt", "b\n")
    write(victim / "sub" / "deep" / "c.txt", "c\n")
    return victim


def snapshot(folder: Path) -> dict[str, bytes | None]:
    if not folder.is_dir():
        return {"<missing folder>": None}
    return {
        item.relative_to(folder).as_posix(): item.read_bytes()
        if item.is_file()
        else None
        for item in sorted(folder.rglob("*"))
    }


class FinishRun:
    """finish(wt) on a thread, so a test can act while it waits and bound how long it takes."""

    def __init__(self, env: Env, wt: Worktree) -> None:
        self._errors: list[BaseException] = []
        self._done = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(env, wt), daemon=True, name="finish"
        )

    def _run(self, env: Env, wt: Worktree) -> None:
        try:
            env.gw().finish(wt)
        except BaseException as exc:  # reported by result()
            self._errors.append(exc)
        finally:
            self._done.set()

    def start(self) -> FinishRun:
        self._thread.start()
        return self

    def result(self, timeout: float = DEADLINE) -> WorktreeError | None:
        """None when finish succeeded, the WorktreeError when it refused."""
        if not self._done.wait(timeout):
            pytest.fail(f"finish did not return within {timeout} s (a loop or a hang)")
        if not self._errors:
            return None
        error = self._errors[0]
        if isinstance(error, WorktreeError):
            assert str(error).strip(), "a refusal needs a plain-English message"
            return error
        raise AssertionError(
            f"finish raised {type(error).__name__}, not WorktreeError"
        ) from error


def finish_bounded(env: Env, wt: Worktree) -> WorktreeError | None:
    return FinishRun(env, wt).start().result()


def assert_finished_or_whole(
    env: Env, wt: Worktree, outcome: WorktreeError | None
) -> None:
    """Success: gone, unregistered, branch kept. Refusal: whole, registered, usable."""
    assert branch_exists(env.repo, wt.branch)
    if outcome is None:
        assert not wt.path.exists()
        assert wt.path.resolve() not in registered(env.repo)
        return
    assert wt.path.is_dir()
    assert (wt.path / ".git").exists()
    assert wt.path.resolve() in registered(env.repo)
    assert (wt.path / "README.md").read_text(encoding="utf-8") == "base\n"
    assert env.gw().start(wt.project, wt.story_id, wt.touches) == wt, (
        "after a refusal, start must return the same worktree"
    )


@dataclass
class Guard:
    """What must be true at the end of every test where it applies.

    The victim folder is whole, the main checkout and its branches are unchanged, and
    another worktree (started here, with an ignored marker file) is untouched.
    """

    env: Env
    victim: Path | None
    victim_before: dict[str, bytes | None]
    refs_before: str
    main_head: str
    main_status: str
    registrations: set[Path]
    other: Worktree
    marker: Path
    other_head: str

    @staticmethod
    def make(env: Env, victim: Path | None = None) -> Guard:
        other = env.start(OTHER_STORY)
        marker = write(other.path / ".tmp" / "marker.txt", "other worktree\n")
        return Guard(
            env=env,
            victim=victim,
            victim_before={} if victim is None else snapshot(victim),
            refs_before=git_raw(env.repo, "for-each-ref"),
            main_head=head_sha(env.repo),
            main_status=git_raw(env.repo, "status", "--porcelain=v1"),
            registrations=registered(env.repo),
            other=other,
            marker=marker,
            other_head=head_sha(other.path),
        )

    def check(self, *, removed: Path | None = None, refs: bool = True) -> None:
        env = self.env
        if self.victim is not None:
            assert self.victim.is_dir(), "the victim folder is gone"
            assert snapshot(self.victim) == self.victim_before, (
                "a file outside the worktree was changed or deleted"
            )
        if refs:
            assert git_raw(env.repo, "for-each-ref") == self.refs_before
        else:
            for ref in ("refs/heads/main", "refs/heads/phase/p1"):
                assert ref in self.refs_before
                assert ref_sha(env.repo, ref) in self.refs_before
        assert head_sha(env.repo) == self.main_head
        assert git_raw(env.repo, "status", "--porcelain=v1") == self.main_status
        assert (env.repo / "README.md").read_text(encoding="utf-8") == "base\n"
        expected = set(self.registrations)
        if removed is not None:
            expected.discard(removed.resolve())
        assert expected <= registered(env.repo)
        assert self.other.path.resolve() in registered(env.repo)
        assert self.marker.read_text(encoding="utf-8") == "other worktree\n"
        assert head_sha(self.other.path) == self.other_head
        assert git(self.other.path, "symbolic-ref", "HEAD") == (
            f"refs/heads/{self.other.branch}"
        )


def spawn_link_maker(link: Path, target: Path, delay: float) -> subprocess.Popen[bytes]:
    """Another process that waits, then makes a junction (Windows) or symlink at `link`."""
    code = (
        "import os, sys, time\n"
        "link, target, delay = sys.argv[1], sys.argv[2], float(sys.argv[3])\n"
        "time.sleep(delay)\n"
        "os.makedirs(os.path.dirname(link), exist_ok=True)\n"
        "if os.name == 'nt':\n"
        "    import _winapi\n"
        "    _winapi.CreateJunction(target, link)\n"
        "else:\n"
        "    os.symlink(target, link, target_is_directory=True)\n"
    )
    return subprocess.Popen(
        [str(base_python()), "-I", "-c", code, str(link), str(target), str(delay)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop_process(proc: subprocess.Popen[bytes]) -> None:
    """Always end a child this test started; safe to call twice."""
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except OSError:
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=DEADLINE)


def is_windows() -> bool:
    return os.name == "nt"
