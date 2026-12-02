"""LV-fix acceptance AC7: tool caches neither block an edit-mode run nor get committed.

A builder that ran ruff, pytest, mypy or coverage leaves git-ignored cache files in the
worktree. The runner used to count them as "Unexpected change to .ruff_cache/..." and
block the build. They must be ignored (and never committed); every other new ignored file
outside touches, a cache folder that is a link, and anything under the protected paths
stay violations.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from agent_support import (
    BASE_REF,
    FAKE_MAIN,
    Harness,
    Step,
    branch_head,
    commit_files,
    git,
    result_step,
    sleep_step,
    write,
    write_step,
)
from codex_support import (
    CLAUDE,
    PROFILE_IDS,
    PROFILES,
    PROMPT6,
    STORY6,
    Profile,
    execute,
    make_runner,
    spec_for,
)

from grithstow.agents import RunStatus

BASE_IGNORE = ".venv/\n.tmp/\n__pycache__/\n.coverage\n.coverage.*\nbuild/\n.env\n"
TOOL_DIRS_IGNORE = ".ruff_cache/\n.pytest_cache/\n.mypy_cache/\n"
CACHEDIR_TAG = "Signature: 8a477f597d28d172789f06886806bc55\n"
FEATURE = "src/app/feature.py"


def commit_gitignore(h: Harness, text: str) -> None:
    """The product's own .gitignore, on the base branch the worktree starts from."""
    git(h.repo, "checkout", "-q", BASE_REF)
    write(h.repo / ".gitignore", text)
    git(h.repo, "add", ".gitignore")
    git(h.repo, "commit", "-q", "-m", "product gitignore")
    git(h.repo, "checkout", "-q", "main")


def valid_edit() -> Step:
    return write_step(FEATURE, "def feature():\n    return 2\n")


def self_ignored(folder: str, *names: str) -> list[Step]:
    """A tool cache that carries its own .gitignore, as ruff, pytest and mypy write."""
    return [
        write_step(f"{folder}/.gitignore", "*\n"),
        write_step(f"{folder}/CACHEDIR.TAG", CACHEDIR_TAG),
        *(write_step(f"{folder}/{name}", "cache\n") for name in names),
    ]


def plain(folder: str, *names: str) -> list[Step]:
    return [write_step(f"{folder}/{name}", "cache\n") for name in names]


RUFF = ("0.12.0/1234567890", "0.12.0/abcdef")
PYTEST = ("v/cache/lastfailed", "v/cache/nodeids", "README.md")
MYPY = ("3.12/builtins.data.json", "3.12/builtins.meta.json")
# AC13: any .pyc written by an agent run is a violation, in a __pycache__ or not.
PYCACHE: list[Step] = [
    write_step("__pycache__/m.cpython-312.pyc", "pyc"),
    write_step("tests/__pycache__/t.cpython-312.pyc", "pyc"),
    write_step("src/app/__pycache__/feature.cpython-312.pyc", "pyc"),
]
COVERAGE: list[Step] = [write_step(".coverage", "sqlite")]
COVERAGE_SUFFIX: list[Step] = [
    write_step(".coverage.host.1234.567890", "sqlite"),
    write_step(".coverage.host.1234.567891", "sqlite"),
]

# (name, steps, product .gitignore)
CACHES: list[tuple[str, list[Step], str]] = [
    ("ruff-own-gitignore", self_ignored(".ruff_cache", *RUFF), BASE_IGNORE),
    ("pytest-own-gitignore", self_ignored(".pytest_cache", *PYTEST), BASE_IGNORE),
    ("mypy-own-gitignore", self_ignored(".mypy_cache", *MYPY), BASE_IGNORE),
    (
        "ruff-product-gitignore",
        plain(".ruff_cache", *RUFF),
        BASE_IGNORE + TOOL_DIRS_IGNORE,
    ),
    (
        "pytest-product-gitignore",
        plain(".pytest_cache", *PYTEST),
        BASE_IGNORE + TOOL_DIRS_IGNORE,
    ),
    (
        "mypy-product-gitignore",
        plain(".mypy_cache", *MYPY),
        BASE_IGNORE + TOOL_DIRS_IGNORE,
    ),
    ("coverage", COVERAGE, BASE_IGNORE),
    ("coverage-suffix", COVERAGE_SUFFIX, BASE_IGNORE),
]


def assert_only_the_edit_was_committed(h: Harness) -> None:
    head = branch_head(h.repo, f"story/{STORY6}")
    assert commit_files(h.repo, head) == [FEATURE]


@pytest.mark.parametrize(
    ("steps", "ignore"),
    [(case[1], case[2]) for case in CACHES],
    ids=[case[0] for case in CACHES],
)
def test_ac7_a_tool_cache_does_not_block_a_claude_run_and_is_not_committed(
    harness: Harness, steps: list[Step], ignore: str
) -> None:
    commit_gitignore(harness, ignore)

    result = execute(harness, CLAUDE, [*steps, valid_edit(), result_step("done")])

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    assert len(result.commits) == 1
    assert_only_the_edit_was_committed(harness)


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac7_every_cache_at_once_does_not_block_either_vendor(
    harness: Harness, profile: Profile
) -> None:
    commit_gitignore(harness, BASE_IGNORE)
    steps = [
        *self_ignored(".ruff_cache", *RUFF),
        *self_ignored(".pytest_cache", *PYTEST),
        *self_ignored(".mypy_cache", *MYPY),
        *COVERAGE,
        *COVERAGE_SUFFIX,
        valid_edit(),
        result_step("done"),
    ]

    result = execute(harness, profile, steps)

    assert result.status is RunStatus.OK, result.violations
    assert result.violations == ()
    assert_only_the_edit_was_committed(harness)


def test_ac7_a_cache_alone_is_no_change_not_a_violation(harness: Harness) -> None:
    commit_gitignore(harness, BASE_IGNORE)

    result = execute(
        harness, CLAUDE, [*self_ignored(".ruff_cache", *RUFF), result_step("done")]
    )

    assert result.status is RunStatus.NO_CHANGE, result.violations
    assert result.violations == ()
    assert result.commits == ()


# ---- what is still a violation ----------------------------------------------------


def assert_violation(h: Harness, steps: list[Step], *expected: str) -> None:
    result = execute(h, CLAUDE, [*steps, valid_edit(), result_step("done")])

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.commits == ()
    for name in expected:
        assert any(name in item for item in result.violations), result.violations
    assert not any("cache" in item.lower() for item in result.violations), (
        result.violations
    )
    assert branch_head(h.repo, f"story/{STORY6}") == result.base_sha


def test_ac7_another_new_ignored_file_outside_touches_is_still_a_violation(
    harness: Harness,
) -> None:
    commit_gitignore(harness, BASE_IGNORE)

    assert_violation(
        harness,
        [*self_ignored(".ruff_cache", *RUFF), write_step("build/x", "artifact\n")],
        "build/x",
    )


def test_ac7_an_ignored_env_file_is_still_a_violation(harness: Harness) -> None:
    commit_gitignore(harness, BASE_IGNORE)

    assert_violation(
        harness,
        [*self_ignored(".pytest_cache", *PYTEST), write_step(".env", "TOKEN=x\n")],
        ".env",
    )


def test_ac7_a_protected_path_is_still_a_violation_next_to_a_cache(
    harness: Harness,
) -> None:
    commit_gitignore(harness, BASE_IGNORE)

    assert_violation(
        harness,
        [
            *self_ignored(".mypy_cache", *MYPY),
            write_step(".claude/settings.local.json", "{}\n"),
        ],
        "settings.local.json",
    )


LINK_SCRIPT = """\
import os
import sys

target, link = sys.argv[1], sys.argv[2]
try:
    os.symlink(target, link, target_is_directory=True)
except OSError:
    import _winapi

    _winapi.CreateJunction(target, link)
"""


def link_launcher(h: Harness, script: Path, target: Path, name: str) -> Path:
    """The fake claude, started after a link `name` -> target is made in the worktree."""
    bin_dir = h.root / "link-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    launcher = bin_dir / ("claude.cmd" if sys.platform == "win32" else "claude")
    if sys.platform == "win32":
        text = (
            "@echo off\r\n"
            f'"{python}" -I "{script}" "{target}" "{name}"\r\n'
            f'"{python}" -I "{FAKE_MAIN}" "{h.plan_path}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
        )
    else:
        text = (
            "#!/bin/sh\n"
            f'"{python}" -I "{script}" "{target}" "{name}"\n'
            f'exec "{python}" -I "{FAKE_MAIN}" "{h.plan_path}" "$@"\n'
        )
    launcher.write_bytes(text.encode("utf-8"))
    launcher.chmod(0o755)
    return launcher


@pytest.mark.parametrize("name", [".ruff_cache", ".pytest_cache", "__pycache__"])
def test_ac7_a_cache_folder_that_is_a_link_is_still_a_violation(
    harness: Harness, tmp_path: Path, name: str
) -> None:
    script = write(tmp_path / "make_link.py", LINK_SCRIPT)
    elsewhere = tmp_path / "elsewhere"
    write(elsewhere / "data", "outside the worktree\n")
    probe = subprocess.run(
        [sys.executable, "-I", str(script), str(elsewhere), str(tmp_path / "probe")],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("this platform cannot create a symlink or a junction here")
    commit_gitignore(harness, BASE_IGNORE)
    launcher = link_launcher(harness, script, elsewhere, name)
    harness.set_plan([valid_edit(), result_step("done")])
    wt = harness.worktree(STORY6)

    result = make_runner(CLAUDE, harness, program=launcher).run(
        spec_for(CLAUDE), wt, PROMPT6
    )

    assert result.status is RunStatus.POLICY_VIOLATION, result.violations
    assert result.commits == ()
    assert any(name in item for item in result.violations), result.violations


# ---- AC13: any .pyc is a violation -----------------------------------------------

PYC_PATHS = [
    "__pycache__/m.cpython-312.pyc",
    "tests/__pycache__/t.cpython-312.pyc",
    "src/app/__pycache__/feature.cpython-312.pyc",
    "src/x.pyc",
    "x.pyc",
    "src/app/x.pyc",
]


@pytest.mark.parametrize("path", PYC_PATHS)
def test_ac13_any_pyc_is_a_violation_inside_or_outside_touches(
    harness: Harness, path: str
) -> None:
    commit_gitignore(harness, BASE_IGNORE + "*.pyc\n")

    result = execute(
        harness,
        CLAUDE,
        [write_step(path, "pyc"), valid_edit(), result_step("done")],
    )

    assert result.status is RunStatus.POLICY_VIOLATION, result.status
    assert any(path in item for item in result.violations), result.violations
    assert result.commits == ()


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac13_a_pyc_next_to_a_valid_edit_blocks_either_vendor(
    harness: Harness, profile: Profile
) -> None:
    commit_gitignore(harness, BASE_IGNORE)

    result = execute(harness, profile, [*PYCACHE, valid_edit(), result_step("done")])

    assert result.status is RunStatus.POLICY_VIOLATION
    assert result.commits == ()
    for path in (
        "__pycache__/m.cpython-312.pyc",
        "tests/__pycache__/t.cpython-312.pyc",
    ):
        assert any(path in item for item in result.violations), result.violations


# ---- AC14: exempt cache files are gone after every edit-mode run ------------------

CACHE_FILES = [
    ".ruff_cache/0.12.0/1234567890",
    ".pytest_cache/v/cache/lastfailed",
    ".mypy_cache/3.12/builtins.data.json",
    ".coverage",
    ".coverage.host.1234.567890",
]


def cache_steps() -> list[Step]:
    return [
        *self_ignored(".ruff_cache", "0.12.0/1234567890"),
        *self_ignored(".pytest_cache", "v/cache/lastfailed"),
        *self_ignored(".mypy_cache", "3.12/builtins.data.json"),
        *COVERAGE,
        *COVERAGE_SUFFIX,
    ]


def assert_caches_gone(wt_path: Path) -> None:
    for name in (".ruff_cache", ".pytest_cache", ".mypy_cache"):
        assert not (wt_path / name).exists(), f"{name} was left in the worktree"
    assert not (wt_path / ".coverage").exists()
    assert not list(wt_path.glob(".coverage.*"))


@pytest.mark.parametrize("profile", PROFILES, ids=PROFILE_IDS)
def test_ac14_caches_are_gone_after_an_ok_run_and_never_committed(
    harness: Harness, profile: Profile
) -> None:
    commit_gitignore(harness, BASE_IGNORE)
    wt = harness.worktree(STORY6)

    result = execute(
        harness, profile, [*cache_steps(), valid_edit(), result_step("done")]
    )

    assert result.status is RunStatus.OK, result.violations
    assert_only_the_edit_was_committed(harness)
    assert_caches_gone(wt.path)
    assert (wt.path / FEATURE).is_file()


def test_ac14_caches_are_gone_after_a_violation(harness: Harness) -> None:
    commit_gitignore(harness, BASE_IGNORE)
    wt = harness.worktree(STORY6)

    result = execute(
        harness,
        CLAUDE,
        [*cache_steps(), write_step("server/app.py", "outside\n"), result_step("x")],
    )

    assert result.status is RunStatus.POLICY_VIOLATION
    assert_caches_gone(wt.path)
    assert (wt.path / "server" / "app.py").is_file(), "evidence was removed"


def test_ac14_caches_are_gone_after_an_agent_error(harness: Harness) -> None:
    commit_gitignore(harness, BASE_IGNORE)
    wt = harness.worktree(STORY6)

    execute(
        harness,
        CLAUDE,
        [*cache_steps(), result_step("failed", error=True)],
        exit_code=1,
    )

    assert_caches_gone(wt.path)


def test_ac14_caches_are_gone_after_a_killed_run(harness: Harness) -> None:
    commit_gitignore(harness, BASE_IGNORE)
    wt = harness.worktree(STORY6)

    execute(harness, CLAUDE, [*cache_steps(), sleep_step(60)], timeout_s=3)

    assert_caches_gone(wt.path)
