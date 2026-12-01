"""S0-7 publish and Git filters: the host's config is not the story's config.

Git for Windows ships a system config with filter.lfs.* and many hosts have the same in the
global one. Publishing must work there: the Git calls publish makes (and the push they
lead to) run without the system and the global config. A filter (clean, smudge, process)
that the repository's own config or the worktree's config defines is still refused,
because status could start it, and so is one that the local config pulls in through
include.path.

Each test plants its filter command in a config file of its own: a script that writes a
marker file. A marker means a command ran. Nothing is written outside tmp_path.
Interface and assumptions: prs_support.py (A1 to A9); conftest.py isolates Git, and the
tests below replace GIT_CONFIG_GLOBAL (and, for the system case, GIT_CONFIG_NOSYSTEM).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from prs_support import BRANCH, Harness, commit_file, git, run_git, write

from grithstow.prs import PrError

FILTER_KINDS = ("clean", "smudge", "process")


def posix(path: Path) -> str:
    return path.as_posix()


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Planted:
    """A filter command that writes `marker` when Git starts it."""

    def __init__(self, folder: Path) -> None:
        script = folder / "plant_marker.py"
        write(
            script,
            "import sys\nfrom pathlib import Path\n\n"
            'Path(sys.argv[1]).write_text("ran", encoding="utf-8")\n',
        )
        self.marker = folder / "filter-ran.txt"
        python = posix(Path(sys.executable))
        self.command = f'"{python}" "{posix(script)}" "{posix(self.marker)}"'

    def section(
        self, driver: str = "lfs", kinds: tuple[str, ...] = FILTER_KINDS
    ) -> str:
        lines = [f'[filter "{driver}"]']
        lines += [f"\t{kind} = {quoted(self.command)}" for kind in kinds]
        lines.append("\trequired = true")
        return "\n".join(lines) + "\n"

    def ran(self) -> bool:
        return self.marker.exists()


@pytest.fixture
def planted(tmp_path: Path) -> Planted:
    folder = tmp_path / "planted"
    folder.mkdir()
    return Planted(folder)


def host_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
    kinds: tuple[str, ...] = FILTER_KINDS,
) -> Path:
    """Make a global config of the host's kind (filter.lfs.*) the one Git would read."""
    config = tmp_path / "host-global.gitconfig"
    write(config, planted.section(kinds=kinds))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", posix(config))
    return config


def attribute_everything(harness: Harness) -> None:
    """Track all files with the lfs filter, as `git lfs install` and track would."""
    commit_file(
        harness.story.worktree, ".gitattributes", "* filter=lfs\n", "S0-7: attributes"
    )


def publish_refused(harness: Harness) -> None:
    ticket, report = harness.green()
    with pytest.raises(PrError):
        harness.opener().publish(ticket, harness.worktree, report)
    assert harness.spy.pushes == []
    assert harness.host.open_calls == 0
    assert harness.host.find(BRANCH) is None


# ------------------------------------------------- the host's config is ignored


def test_the_planted_filter_is_live_when_git_reads_the_global_config(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    attribute_everything(harness)
    host_config(tmp_path, monkeypatch, planted, kinds=("clean", "smudge"))

    write(harness.story.worktree / "probe.txt", "probe\n")
    git(harness.story.worktree, "add", "probe.txt")

    assert planted.ran()


def test_a_global_config_with_filter_lfs_does_not_stop_publishing(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    attribute_everything(harness)
    ticket, report = harness.green()
    head = harness.story.head()
    host_config(tmp_path, monkeypatch, planted)

    pr = harness.opener().publish(ticket, harness.worktree, report)

    assert pr.draft is True
    assert pr.head_sha == head
    assert harness.spy.pushes == [BRANCH]
    assert harness.spy.remote_sha(harness.worktree) == head
    assert len(harness.host.opened) == 1


def test_publishing_again_with_a_global_filter_config_updates_the_same_pr(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    attribute_everything(harness)
    ticket, report = harness.green()
    host_config(tmp_path, monkeypatch, planted)
    opener = harness.opener()

    first = opener.publish(ticket, harness.worktree, report)
    second = opener.publish(ticket, harness.worktree, report)

    assert second.ref == first.ref
    assert harness.host.open_calls == 1
    assert harness.host.updates == 1
    assert harness.spy.pushes == [BRANCH]


def test_a_filter_command_in_the_global_config_never_runs_while_publishing(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    attribute_everything(harness)
    ticket, report = harness.green()
    host_config(tmp_path, monkeypatch, planted)

    harness.opener().publish(ticket, harness.worktree, report)

    assert not planted.ran()


def test_a_filter_command_in_the_global_config_does_not_run_on_a_dirty_worktree(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    # Status compares a changed tracked file through its clean filter; the refusal for
    # uncommitted changes must come without starting the host's command.
    attribute_everything(harness)
    ticket, report = harness.green()
    write(harness.story.worktree / "README.md", "changed after the report\n")
    host_config(tmp_path, monkeypatch, planted)

    with pytest.raises(PrError):
        harness.opener().publish(ticket, harness.worktree, report)

    assert not planted.ran()
    assert harness.spy.pushes == []
    assert harness.host.open_calls == 0


def test_a_system_config_with_filter_lfs_does_not_stop_publishing(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    # Git reads the system config of the host unless GIT_CONFIG_NOSYSTEM is set (conftest
    # sets it for every test). Git for Windows keeps filter.lfs.* there. This test lets the
    # real one be read, so it only has teeth on a host that has it; on any other host it
    # falls back to a global config with the filter, the same as the tests above.
    attribute_everything(harness)
    ticket, report = harness.green()
    head = harness.story.head()
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    system = run_git(harness.story.worktree, "config", "--system", "--list")
    host_has_lfs = any(
        line.lower().startswith("filter.lfs.") for line in system.stdout.splitlines()
    )
    if not host_has_lfs:
        host_config(tmp_path, monkeypatch, planted)

    pr = harness.opener().publish(ticket, harness.worktree, report)

    assert pr.head_sha == head
    assert harness.spy.pushes == [BRANCH]
    assert not planted.ran()


# ------------------------------------- a filter of the repository is still refused


@pytest.mark.parametrize("kind", FILTER_KINDS)
@pytest.mark.parametrize("driver", ["lfs", "other"])
def test_a_filter_in_the_repository_config_is_refused(
    harness: Harness, planted: Planted, driver: str, kind: str
) -> None:
    attribute_everything(harness)
    git(
        harness.story.worktree,
        "config",
        "--local",
        f"filter.{driver}.{kind}",
        planted.command,
    )

    publish_refused(harness)

    assert not planted.ran()


def test_a_filter_in_the_repository_config_is_refused_beside_a_host_filter_config(
    harness: Harness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planted: Planted,
) -> None:
    attribute_everything(harness)
    git(
        harness.story.worktree,
        "config",
        "--local",
        "filter.lfs.clean",
        planted.command,
    )
    host_config(tmp_path, monkeypatch, planted)

    publish_refused(harness)

    assert not planted.ran()


@pytest.mark.parametrize("kind", FILTER_KINDS)
def test_a_filter_in_the_worktree_config_is_refused(
    harness: Harness, planted: Planted, kind: str
) -> None:
    attribute_everything(harness)
    path = harness.story.worktree
    git(path, "config", "--local", "extensions.worktreeConfig", "true")
    git(path, "config", "--worktree", f"filter.lfs.{kind}", planted.command)

    publish_refused(harness)

    assert not planted.ran()


@pytest.mark.parametrize("kind", FILTER_KINDS)
def test_a_filter_pulled_in_by_include_path_in_the_local_config_is_refused(
    harness: Harness, tmp_path: Path, planted: Planted, kind: str
) -> None:
    attribute_everything(harness)
    included = tmp_path / "included.gitconfig"
    write(included, planted.section(kinds=(kind,)))
    git(harness.story.worktree, "config", "--local", "include.path", posix(included))

    publish_refused(harness)

    assert not planted.ran()


def test_a_filter_pulled_in_through_a_relative_include_path_is_refused(
    harness: Harness, planted: Planted
) -> None:
    attribute_everything(harness)
    path = harness.story.worktree
    git_dir = Path(git(path, "rev-parse", "--absolute-git-dir"))
    write(git_dir / "extra.gitconfig", planted.section())
    git(path, "config", "--local", "include.path", "extra.gitconfig")

    publish_refused(harness)

    assert not planted.ran()
