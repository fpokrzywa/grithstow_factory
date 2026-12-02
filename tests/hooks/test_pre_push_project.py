"""S0-1 R3: the pre-push hook binds a non-local destination to the checkout's project.

install.sh takes --project <owner/repo> and writes it next to the installed hook. The
hook refuses a non-local URL unless that record exists and equals the destination
repository. fpokrzywa/modelforge stays refused even if recorded; a local absolute path
is accepted whatever the record says. The installer runs on fresh repositories under
pytest's temp folder, never on this repository, and the hook is called the way git
calls it: `pre-push <remote name> <remote URL>` with the pushed refs on stdin.

The record's file name is not part of the contract: the tests find it as the one file
the installer adds next to the hook.
"""

from __future__ import annotations

import filecmp
import shutil
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from repo_support import PRE_PUSH_HOOK, run_bash, scrubbed_env
from s01_support import (
    InstalledHook,
    install_hook,
    project_records,
    push_lines,
)

FACTORY = "fpokrzywa/grithstow_factory"
LINNAKE = "fpokrzywa/linnake"
MODELFORGE = "fpokrzywa/modelforge"

URLS: dict[str, tuple[str, ...]] = {
    FACTORY: (
        "https://github.com/fpokrzywa/grithstow_factory.git",
        "git@github.com:fpokrzywa/grithstow_factory.git",
        "ssh://git@github.com/fpokrzywa/grithstow_factory.git",
    ),
    LINNAKE: (
        "https://github.com/fpokrzywa/linnake.git",
        "git@github.com:fpokrzywa/linnake.git",
        "ssh://git@github.com/fpokrzywa/linnake",
    ),
    MODELFORGE: (
        "https://github.com/fpokrzywa/modelforge.git",
        "git@github.com:fpokrzywa/modelforge.git",
    ),
}
UNKNOWN = "https://example.invalid/unrelated/other.git"


def call_hook(installed: InstalledHook, url: str, *refs: str) -> CompletedProcess[str]:
    return run_bash(
        installed.hook,
        ["origin", url],
        env=scrubbed_env(),
        stdin_text=push_lines(*refs),
        cwd=installed.repo,
    )


def installed_for(tmp_path: Path, name: str, project: str) -> InstalledHook:
    installed, proc = install_hook(tmp_path, name, project)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert installed.hook.is_file(), "install.sh did not install the hook"
    return installed


def record_of(installed: InstalledHook) -> Path:
    found = project_records(installed.hooks_dir)
    assert len(found) == 1, (
        f"install.sh must write one project record next to the hook, found {found}"
    )
    return found[0]


def test_installer_records_the_project_next_to_the_hook(tmp_path: Path) -> None:
    installed = installed_for(tmp_path, "records", LINNAKE)

    record = record_of(installed)

    assert record.read_text(encoding="utf-8").strip() == LINNAKE
    assert filecmp.cmp(installed.hook, PRE_PUSH_HOOK, shallow=False)


ACCEPTED: tuple[tuple[str, str, str], ...] = (
    (FACTORY, URLS[FACTORY][0], "story/S0-1"),
    (FACTORY, URLS[FACTORY][0], "phase/p1"),
    (FACTORY, URLS[FACTORY][1], "story/S0-1"),
    (FACTORY, URLS[FACTORY][2], "phase/p3"),
    (LINNAKE, URLS[LINNAKE][0], "story/V0-12"),
    (LINNAKE, URLS[LINNAKE][1], "story/S0-1"),
    (LINNAKE, URLS[LINNAKE][2], "story/S0-1"),
)

# The checkout belongs to one project; every other destination is refused for it, and
# so are the destinations that are refused for everybody.
REFUSED: tuple[tuple[str, str, str], ...] = (
    (LINNAKE, URLS[FACTORY][0], "story/S0-1"),
    (LINNAKE, URLS[FACTORY][0], "phase/p1"),
    (LINNAKE, URLS[FACTORY][1], "story/S0-1"),
    (LINNAKE, URLS[FACTORY][2], "story/S0-1"),
    (FACTORY, URLS[LINNAKE][0], "story/S0-1"),
    (FACTORY, URLS[LINNAKE][1], "story/V0-12"),
    (FACTORY, URLS[LINNAKE][2], "story/S0-1"),
    (LINNAKE, URLS[LINNAKE][0], "phase/p1"),
    (FACTORY, URLS[FACTORY][0], "main"),
    (LINNAKE, URLS[LINNAKE][0], "main"),
    (FACTORY, UNKNOWN, "story/S0-1"),
    (LINNAKE, UNKNOWN, "story/S0-1"),
    (LINNAKE, URLS[MODELFORGE][0], "story/S0-1"),
    (FACTORY, URLS[MODELFORGE][1], "phase/p1"),
)


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> dict[str, InstalledHook]:
    """One installed hook per project, for the tests that only call the hook."""
    root = tmp_path_factory.mktemp("hooks")
    return {
        project: installed_for(root, project.split("/")[1], project)
        for project in (FACTORY, LINNAKE)
    }


@pytest.mark.parametrize(
    ("project", "url", "ref"),
    ACCEPTED,
    ids=[f"{p.split('/')[1]}-{i}" for i, (p, _, _) in enumerate(ACCEPTED)],
)
def test_hook_accepts_the_own_project_destination(
    project: str, url: str, ref: str, shared: dict[str, InstalledHook]
) -> None:
    proc = call_hook(shared[project], url, ref)

    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("project", "url", "ref"),
    REFUSED,
    ids=[f"{p.split('/')[1]}-{i}" for i, (p, _, _) in enumerate(REFUSED)],
)
def test_hook_refuses_any_other_destination(
    project: str, url: str, ref: str, shared: dict[str, InstalledHook]
) -> None:
    proc = call_hook(shared[project], url, ref)

    assert proc.returncode != 0, f"{project} checkout pushed {ref} to {url}"


def test_a_mixed_push_is_refused_as_a_whole(
    shared: dict[str, InstalledHook],
) -> None:
    proc = call_hook(shared[LINNAKE], URLS[LINNAKE][0], "story/S0-1", "main")

    assert proc.returncode != 0


def test_modelforge_is_refused_even_when_it_is_recorded(tmp_path: Path) -> None:
    installed = installed_for(tmp_path, "forged-record", FACTORY)
    record_of(installed).write_text(f"{MODELFORGE}\n", encoding="utf-8")

    accepted = [
        (url, ref)
        for url in URLS[MODELFORGE]
        for ref in ("story/S0-1", "phase/p1")
        if call_hook(installed, url, ref).returncode == 0
    ]

    assert accepted == [], f"recorded {MODELFORGE} accepted {accepted}"


def test_without_a_project_record_no_remote_url_is_accepted(tmp_path: Path) -> None:
    installed = installed_for(tmp_path, "no-record", FACTORY)
    record_of(installed).unlink()

    accepted = [
        url
        for url in (URLS[FACTORY][0], URLS[LINNAKE][0], URLS[FACTORY][1], UNKNOWN)
        if call_hook(installed, url, "story/S0-1").returncode == 0
    ]

    assert accepted == [], f"a hook without a project record accepted {accepted}"


@pytest.mark.parametrize(
    "content",
    [
        "",
        "\n",
        f"{FACTORY}\n",
        f"{LINNAKE}-extra\n",
        f"{LINNAKE}\n{FACTORY}\n",
    ],
    ids=["empty", "newline", "other-project", "longer", "two-lines"],
)
def test_a_record_that_does_not_equal_the_destination_is_refused(
    content: str, tmp_path: Path
) -> None:
    installed = installed_for(tmp_path, "tampered", LINNAKE)
    record_of(installed).write_text(content, encoding="utf-8")

    proc = call_hook(installed, URLS[LINNAKE][0], "story/S0-1")

    assert proc.returncode != 0, f"record {content!r} accepted the linnake destination"


def test_a_record_that_equals_the_destination_is_accepted_with_or_without_eol(
    tmp_path: Path,
) -> None:
    installed = installed_for(tmp_path, "equal", LINNAKE)
    results: dict[str, int] = {}
    for label, content in (("lf", f"{LINNAKE}\n"), ("no-eol", LINNAKE)):
        record_of(installed).write_bytes(content.encode("utf-8"))
        results[label] = call_hook(installed, URLS[LINNAKE][0], "story/S0-1").returncode

    assert results == {"lf": 0, "no-eol": 0}, results


def test_a_local_absolute_path_is_accepted_whatever_the_record_says(
    tmp_path: Path,
) -> None:
    installed = installed_for(tmp_path, "local", FACTORY)
    remote = str(tmp_path / "remote.git")
    refused: list[tuple[str, str]] = []
    for project in (FACTORY, LINNAKE, MODELFORGE):
        record_of(installed).write_text(f"{project}\n", encoding="utf-8")
        for ref in ("story/S0-1", "phase/p1"):
            if call_hook(installed, remote, ref).returncode != 0:
                refused.append((project, ref))
    record_of(installed).unlink()
    for ref in ("story/S0-1", "phase/p1"):
        if call_hook(installed, remote, ref).returncode != 0:
            refused.append(("no record", ref))

    assert refused == [], f"a local path was refused for {refused}"


def test_a_linked_worktree_shares_the_record_of_its_repository(
    tmp_path: Path,
) -> None:
    installed, proc = install_hook(tmp_path, "linked", LINNAKE, linked=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert installed.hook.is_file(), "the hook belongs in the common git folder"
    record_of(installed)

    accepted = call_hook(installed, URLS[LINNAKE][0], "story/S0-1")
    refused = call_hook(installed, URLS[FACTORY][0], "story/S0-1")

    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert refused.returncode != 0


def test_a_hook_with_no_record_beside_it_refuses_every_remote_url(
    tmp_path: Path,
) -> None:
    # No installer involved: the hook file alone, as the older tests copy it.
    folder = tmp_path / "bare-hooks"
    folder.mkdir()
    hook = folder / "pre-push"
    shutil.copyfile(PRE_PUSH_HOOK, hook)
    accepted = [
        url
        for url in (URLS[FACTORY][0], URLS[LINNAKE][0], URLS[LINNAKE][1], UNKNOWN)
        if run_bash(
            hook,
            ["origin", url],
            env=scrubbed_env(),
            stdin_text=push_lines("story/S0-1"),
            cwd=tmp_path,
        ).returncode
        == 0
    ]

    assert accepted == [], f"a hook with no project record accepted {accepted}"
