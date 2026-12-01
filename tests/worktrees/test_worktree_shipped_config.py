"""S0-4 review finding 3: the shipped config/factory.yaml has a workable shape.

With work_root replaced through GRITHSTOW_WORK, no project's repo folder may lie inside
the folder that holds that project's worktrees (work_root/<project>), nor inside
work_root at all. With every repo path replaced by a scratch clone in that same shape,
two stories of each project can be started.

Only tmp_path is used; the shipped file is read, never written.
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import cast

import pytest
import yaml
from worktree_support import TOUCHES, SyncSpy, git, registered, write

from grithstow.worktrees import GitWorktrees, load_config

SHIPPED = Path(__file__).resolve().parents[2] / "config" / "factory.yaml"


def test_the_shipped_repos_are_outside_the_folders_that_hold_the_worktrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "grithstow" / "work"
    monkeypatch.setenv("GRITHSTOW_WORK", work.as_posix())

    cfg = load_config(SHIPPED)

    assert Path(cfg.work_root) == work
    assert cfg.projects, "the shipped config lists no projects"
    # The shipped paths are this Windows host's, so they are read as Windows paths
    # wherever the test runs.
    shipped = cast(dict[str, object], yaml.safe_load(SHIPPED.read_text("utf-8")))
    root = PureWindowsPath(str(shipped["work_root"]))
    projects = cast(dict[str, dict[str, object]], shipped["projects"])
    assert set(projects) == set(cfg.projects)
    assert root.is_absolute()
    for name, fields in projects.items():
        repo = PureWindowsPath(str(fields["repo"]))
        assert repo.is_absolute(), name
        assert not repo.is_relative_to(root), f"{name}: repo is inside work_root"
        assert not root.is_relative_to(repo), f"{name}: work_root is inside repo"


def scratch_clone(path: Path, base_ref: str) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Scratch")
    git(path, "config", "user.email", "scratch@example.invalid")
    write(path / "README.md", "base\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    if base_ref != "main":
        git(path, "branch", base_ref)
    return path


def test_with_scratch_clones_in_that_shape_two_stories_of_each_project_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "grithstow"
    work = base / "work"
    monkeypatch.setenv("GRITHSTOW_WORK", work.as_posix())
    shipped = cast(dict[str, object], yaml.safe_load(SHIPPED.read_text("utf-8")))
    projects = cast(dict[str, dict[str, object]], shipped["projects"])
    clones: dict[str, Path] = {}
    for name, fields in projects.items():
        clones[name] = scratch_clone(base / "repos" / name, str(fields["base_ref"]))
        fields["repo"] = clones[name].as_posix()
    config = write(tmp_path / "factory.yaml", yaml.safe_dump(shipped))

    cfg = load_config(config)

    assert set(cfg.projects) == set(clones)
    for name, project in cfg.projects.items():
        repo = Path(project.repo)
        assert repo == clones[name]
        gw = GitWorktrees(
            repo,
            project=name,
            work_root=Path(cfg.work_root),
            base_ref=project.base_ref,
            sync=SyncSpy(),
            temp_roots=(),
        )
        paths: list[Path] = []
        for story in ("S0-1", "S0-2"):
            wt = gw.start(name, story, TOUCHES)
            assert wt.path.is_dir()
            assert wt.path.resolve().is_relative_to((work / name).resolve())
            assert wt.path.resolve() in registered(repo)
            paths.append(wt.path)
        assert paths[0] != paths[1]
        assert (clones[name] / "README.md").read_text(encoding="utf-8") == "base\n"
        assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
