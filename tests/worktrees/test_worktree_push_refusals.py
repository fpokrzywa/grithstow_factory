"""S0-4 review finding 4b: push refuses a wrong destination before any git push starts.

Origin is pointed at another repository of the same owner, at modelforge, and at
lookalike hosts; origin's remote helper settings and URL rewrites are tried too. The
refusal must come from the URL and config check: every git and subprocess call that
would be a push fails the test when it is reached, and the global git config sends all
https traffic to a dead local proxy, so no packet could leave the machine even if a
broken build got past the check. Only .invalid names, documentation-only names and
local bare repositories are used as destinations that could be pushed to; the https
github.com names (which resolve) are only ever refused or stopped by the dead proxy.
Also: finish refuses assume-unchanged and skip-worktree edits with nothing removed.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from worktree_guard import Guard, finish_bounded
from worktree_support import (
    Env,
    commit_file,
    git,
    remote_refs,
    write,
)

from grithstow.worktrees import Worktree, WorktreeError

OWNER = "fpokrzywa"
BAD_URLS = [
    f"https://github.com/{OWNER}/some-other-project.git",
    f"https://github.com/{OWNER}/modelforge.git",
    f"https://github.com/{OWNER}/modelforge",
    f"https://github.com/{OWNER.upper()}/ModelForge.git",
    f"https://github.com.evil.invalid/{OWNER}/linnake.git",
    f"https://githubb.com/{OWNER}/linnake.git",
    f"https://github.com@evil.invalid/{OWNER}/linnake.git",
    f"https://evil.invalid/github.com/{OWNER}/linnake.git",
    f"ssh://git@github.com.evil.invalid/{OWNER}/linnake.git",
    f"git@github.com.evil.invalid:{OWNER}/linnake.git",
]


class PushReachedError(AssertionError):
    pass


@pytest.fixture
def push_trap(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Sequence[str]]:
    """Fail the test when a git push is started; no https traffic can leave the machine."""
    config = Path(os.environ["GIT_CONFIG_GLOBAL"])
    config.write_text(
        "[http]\n\tproxy = http://127.0.0.1:9/\n[credential]\n\thelper =\n",
        encoding="utf-8",
    )
    reached: list[Sequence[str]] = []
    real_run: Any = subprocess.run
    real_popen: Any = subprocess.Popen

    def check(args: object) -> None:
        if isinstance(args, (list, tuple)) and "push" in cast("Sequence[object]", args):
            reached.append([str(item) for item in cast("Sequence[object]", args)])
            raise PushReachedError(f"git push was started: {args}")

    def guarded_run(args: Any, *rest: Any, **kwargs: Any) -> Any:
        check(args)
        return real_run(args, *rest, **kwargs)

    def guarded_popen(args: Any, *rest: Any, **kwargs: Any) -> Any:
        check(args)
        return real_popen(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    return reached


def committed(env: Env) -> Worktree:
    wt = env.start()
    commit_file(wt.path, "src/app/a.py", "a = 1\n", "S0-4: add a")
    return wt


def assert_refused(
    env: Env, wt: Worktree, reached: Sequence[Sequence[str]], guard: Guard
) -> None:
    with pytest.raises(WorktreeError) as refusal:
        env.gw().push(wt)
    assert str(refusal.value).strip()
    assert not reached, "a push was started before the destination check refused it"
    assert remote_refs(env.remote) == {}
    guard.check()


@pytest.mark.parametrize("url", BAD_URLS)
def test_push_refuses_a_bad_origin_before_any_push_starts(
    env: Env, push_trap: list[Sequence[str]], url: str
) -> None:
    wt = committed(env)
    guard = Guard.make(env)
    git(env.repo, "remote", "set-url", "origin", url)

    assert_refused(env, wt, push_trap, guard)


@pytest.mark.parametrize("url", BAD_URLS[:3] + BAD_URLS[4:6])
def test_push_refuses_a_bad_push_url_even_when_origin_is_local(
    env: Env, push_trap: list[Sequence[str]], url: str
) -> None:
    wt = committed(env)
    guard = Guard.make(env)
    git(env.repo, "config", "remote.origin.pushurl", url)

    assert_refused(env, wt, push_trap, guard)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("remote.origin.vcs", "s04test"),
        ("remote.origin.receivepack", "git-receive-pack"),
    ],
)
def test_push_refuses_a_remote_helper_setting(
    env: Env, push_trap: list[Sequence[str]], key: str, value: str
) -> None:
    wt = committed(env)
    guard = Guard.make(env)
    git(env.repo, "config", key, value)

    assert_refused(env, wt, push_trap, guard)


@pytest.mark.parametrize("where", ["repository config", "global config"])
@pytest.mark.parametrize("kind", ["insteadOf", "pushInsteadOf"])
def test_push_refuses_a_url_rewrite(
    env: Env,
    push_trap: list[Sequence[str]],
    tmp_path: Path,
    where: str,
    kind: str,
) -> None:
    wt = committed(env)
    other = tmp_path / "other.git"
    git(tmp_path, "init", "-q", "--bare", other.name)
    guard = Guard.make(env)
    section = f"url.{other.as_posix()}.{kind}"
    if where == "repository config":
        git(env.repo, "config", section, env.remote.as_posix())
    else:
        git(
            tmp_path,
            "config",
            "--file",
            os.environ["GIT_CONFIG_GLOBAL"],
            section,
            env.remote.as_posix(),
        )

    assert_refused(env, wt, push_trap, guard)
    assert remote_refs(other) == {}


@pytest.mark.parametrize("flag", ["assume-unchanged", "skip-worktree"])
def test_finish_refuses_a_hidden_tracked_edit_and_removes_nothing(
    env: Env, flag: str
) -> None:
    wt = env.start()
    guard = Guard.make(env)
    edited = write(wt.path / "README.md", "edited behind git's back\n")
    git(wt.path, "update-index", f"--{flag}", "README.md")

    outcome = finish_bounded(env, wt)

    assert isinstance(outcome, WorktreeError)
    assert edited.read_text(encoding="utf-8") == "edited behind git's back\n"
    assert wt.path.is_dir()
    assert (wt.path / ".git").exists()
    guard.check()
