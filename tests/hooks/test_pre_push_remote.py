"""S0-1 B4: the pre-push guard also decides by the remote's name and URL.

Git runs the hook as `pre-push <remote name> <remote URL>` and sends one line per ref on
stdin. The contract (ORCHESTRATOR.md, DECISIONS.md) is: fpokrzywa/modelforge refuses
everything; fpokrzywa/linnake accepts only story refs; fpokrzywa/grithstow_factory accepts
story and phase refs; any other URL is refused unless it is a local path. The URLs below
are fake and never contacted: the hook is called the way git calls it.
"""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from repo_support import PRE_PUSH_HOOK, run_bash, scrubbed_env
from s01_support import install_hook

LINNAKE_HTTPS = "https://github.com/fpokrzywa/linnake.git"
LINNAKE_SSH = "git@github.com:fpokrzywa/linnake.git"
MODELFORGE_HTTPS = "https://github.com/fpokrzywa/modelforge.git"
MODELFORGE_SSH = "git@github.com:fpokrzywa/modelforge.git"
FACTORY_HTTPS = "https://github.com/fpokrzywa/grithstow_factory.git"
UNKNOWN_HTTPS = "https://example.invalid/unrelated/other.git"

ACCEPTED: tuple[tuple[str, str], ...] = (
    (LINNAKE_HTTPS, "story/S0-1"),
    (LINNAKE_SSH, "story/S0-1"),
    (FACTORY_HTTPS, "story/S0-1"),
    (FACTORY_HTTPS, "phase/p1"),
)

REFUSED: tuple[tuple[str, str], ...] = (
    (MODELFORGE_HTTPS, "story/S0-1"),
    (MODELFORGE_SSH, "phase/p1"),
    (LINNAKE_HTTPS, "phase/p1"),
    (LINNAKE_SSH, "phase/p3"),
    (UNKNOWN_HTTPS, "story/S0-1"),
    (UNKNOWN_HTTPS, "phase/p1"),
    (LINNAKE_HTTPS, "main"),
    (FACTORY_HTTPS, "main"),
    (UNKNOWN_HTTPS, "main"),
)


def push_line(ref: str) -> str:
    """One stdin line as git sends it: local ref, local sha, remote ref, remote sha."""
    return f"refs/heads/{ref} {'a' * 40} refs/heads/{ref} {'0' * 40}\n"


def run_hook(url: str, ref: str) -> CompletedProcess[str]:
    return run_bash(
        PRE_PUSH_HOOK,
        ["origin", url],
        env=scrubbed_env(),
        stdin_text=push_line(ref),
    )


PROJECT_OF: dict[str, str] = {
    LINNAKE_HTTPS: "fpokrzywa/linnake",
    LINNAKE_SSH: "fpokrzywa/linnake",
    FACTORY_HTTPS: "fpokrzywa/grithstow_factory",
}


@pytest.mark.parametrize(("url", "ref"), ACCEPTED)
def test_hook_accepts_story_and_phase_refs_for_the_allowed_destinations(
    url: str, ref: str, tmp_path: Path
) -> None:
    # Changed for S0-1 R3: a non-local destination is accepted only from a checkout
    # whose installed project record names it (the old test called the bare hook file
    # and accepted these URLs from any checkout, which was the hole).
    installed, installer = install_hook(tmp_path, "accepted", PROJECT_OF[url])
    assert installer.returncode == 0, installer.stdout + installer.stderr

    proc = run_bash(
        installed.hook,
        ["origin", url],
        env=scrubbed_env(),
        stdin_text=push_line(ref),
        cwd=installed.repo,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(("url", "ref"), REFUSED)
def test_hook_refuses_refs_the_destination_does_not_allow(url: str, ref: str) -> None:
    proc = run_hook(url, ref)

    assert proc.returncode != 0, f"push of {ref} to {url} was accepted"


def test_hook_accepts_a_story_ref_to_a_local_path_remote(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"

    proc = run_bash(
        PRE_PUSH_HOOK,
        ["origin", str(remote)],
        env=scrubbed_env(),
        stdin_text=push_line("story/S0-1"),
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
