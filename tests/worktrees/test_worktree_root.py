"""S0-4 criterion 4: work_root is checked before anything is created; load_config reads it.

Refused before anything is created: a work_root inside a git checkout, a work_root under
a temp root, and a relative work_root. The temp roots are an explicit parameter
(temp_roots); the default (None) means the system temp folders, and that default is
checked here too. A missing parent of work_root is created. load_config reads work_root
and the projects, and GRITHSTOW_WORK overrides work_root.
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path

import pytest
from worktree_support import PROJECT, STORY, TOUCHES, Env, write

from grithstow.worktrees import WorktreeError, load_config


def test_work_root_inside_a_checkout_is_refused_before_anything_is_created(
    env: Env,
) -> None:
    root = env.repo / "work"

    with pytest.raises(WorktreeError):
        env.gw(root).start(PROJECT, STORY, TOUCHES)

    assert not root.exists()
    assert env.sync.calls == []


def test_work_root_under_an_explicit_temp_root_is_refused_before_anything_is_created(
    env: Env, tmp_path: Path
) -> None:
    temp_root = tmp_path / "temp"
    root = temp_root / "work"

    with pytest.raises(WorktreeError):
        env.gw(root, temp_roots=(temp_root,)).start(PROJECT, STORY, TOUCHES)

    assert not root.exists()
    assert env.sync.calls == []


def test_the_default_temp_roots_refuse_a_work_root_under_the_system_temp_folder(
    env: Env,
) -> None:
    parent = Path(tempfile.gettempdir()) / f"grithstow-s04-{uuid.uuid4().hex}"
    root = parent / "work"
    try:
        with pytest.raises(WorktreeError):
            env.gw(root, temp_roots=None).start(PROJECT, STORY, TOUCHES)
        assert not parent.exists()
        assert env.sync.calls == []
    finally:
        # Only ever removes this test's own uuid folder, and only if a broken build made it.
        shutil.rmtree(parent, ignore_errors=True)


def test_a_relative_work_root_is_refused_before_anything_is_created(env: Env) -> None:
    relative = Path(f"grithstow-s04-relative-{uuid.uuid4().hex}")

    with pytest.raises(WorktreeError):
        env.gw(relative).start(PROJECT, STORY, TOUCHES)

    assert not (Path.cwd() / relative).exists()
    assert not (env.repo / relative).exists()
    assert env.sync.calls == []


def test_a_missing_parent_of_work_root_is_created(env: Env) -> None:
    root = env.work_root.parent / "missing" / "parent" / "work"
    assert not root.exists()

    wt = env.gw(root).start(PROJECT, STORY, TOUCHES)

    assert root.is_dir()
    assert wt.path.is_dir()
    assert wt.path.resolve().is_relative_to(root.resolve())


def test_load_config_reads_work_root_and_the_project_repo_and_base(
    env: Env, tmp_path: Path
) -> None:
    config = write(
        tmp_path / "factory.yaml",
        "\n".join(
            [
                f'work_root: "{(env.work_root.parent / "from-file").as_posix()}"',
                "projects:",
                "  linnake:",
                f'    repo: "{env.repo.as_posix()}"',
                "    base_ref: phase/p1",
                "",
            ]
        ),
    )

    cfg = load_config(config)

    assert Path(cfg.work_root) == env.work_root.parent / "from-file"
    project = cfg.projects["linnake"]
    assert Path(project.repo) == env.repo
    assert project.base_ref == "phase/p1"


def test_grithstow_work_overrides_the_work_root_in_the_config_file(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = write(
        tmp_path / "factory.yaml",
        "\n".join(
            [
                f'work_root: "{(env.work_root.parent / "from-file").as_posix()}"',
                "projects:",
                "  linnake:",
                f'    repo: "{env.repo.as_posix()}"',
                "    base_ref: phase/p1",
                "",
            ]
        ),
    )
    monkeypatch.setenv("GRITHSTOW_WORK", (env.work_root.parent / "from-env").as_posix())

    cfg = load_config(config)

    assert Path(cfg.work_root) == env.work_root.parent / "from-env"
