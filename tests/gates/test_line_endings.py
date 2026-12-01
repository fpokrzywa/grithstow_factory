"""S0-1 criterion 6 (.gitattributes): every text file is LF, including with core.autocrlf on.

autocrlf is on for Freddie's Windows host and would break the .sh scripts, so the
attribute must force LF on checkout. The behaviour is checked with real git.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable

from repo_support import GITATTRIBUTES, Repo, git, scrubbed_env

SCRIPT_PATH = "tools/lanes/x.sh"
SCRIPT_TEXT = "#!/usr/bin/env bash\necho ok\n"


def test_gitattributes_forces_text_auto_and_lf_eol(
    new_repo: Callable[[str], Repo],
) -> None:
    assert GITATTRIBUTES.is_file(), ".gitattributes is not built yet"
    assert b"\r" not in GITATTRIBUTES.read_bytes(), ".gitattributes itself must be LF"
    repo = new_repo("attributes")
    shutil.copyfile(GITATTRIBUTES, repo.path / ".gitattributes")
    paths = (
        "tools/lanes/codex.sh",
        "tools/gates/run_all.sh",
        "src/grithstow/gates/x.py",
        "README.md",
    )

    listing = git(repo.path, "check-attr", "text", "eol", "--", *paths).stdout

    found = {tuple(line.split(": ", 2)) for line in listing.splitlines()}
    for path in paths:
        assert (path, "text", "auto") in found, listing
        assert (path, "eol", "lf") in found, listing


def test_lf_script_checks_out_as_lf_with_autocrlf_on(
    new_repo: Callable[[str], Repo],
) -> None:
    assert GITATTRIBUTES.is_file(), ".gitattributes is not built yet"
    repo = new_repo("eol")
    shutil.copyfile(GITATTRIBUTES, repo.path / ".gitattributes")
    script = repo.write(SCRIPT_PATH, SCRIPT_TEXT)
    repo.commit("lf script")
    script.unlink()

    subprocess.run(
        ["git", "-c", "core.autocrlf=true", "checkout", "--", SCRIPT_PATH],
        cwd=repo.path,
        capture_output=True,
        env=scrubbed_env(),
        check=True,
        timeout=120,
    )

    assert script.read_bytes() == SCRIPT_TEXT.encode("utf-8")
