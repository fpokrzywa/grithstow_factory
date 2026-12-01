"""S0-1 R2: a test that changes a tracked file's git mode is tests.modified_tree.

The tests gate runs the PR's tests in a throwaway clone and then compares it with HEAD.
The comparison must cover the git mode of every tracked path (regular, executable,
symlink, gitlink), not only the bytes. The fixture test below changes the mode of
several tracked files at once, each the way a test can on this platform: through git's
index (everywhere, and the only way on Windows, where the file system has no executable
bit) and with a real chmod where the platform has one. The finding paths must be exactly
the files whose mode changed: files it only reads, or sets to the mode they have, stay
out, and so does an untracked scratch file.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from repo_support import NOQA_E402, GateRun, Repo, gate_findings, gate_result, git

TEXT = "#!/bin/sh\necho ok\n"
REGULAR = ("set_x.sh", "link.sh", "gitlink.sh", "native_set.sh", "same.sh", "read.sh")
EXECUTABLE = ("clear_x.sh", "native_clear.sh")
CHANGED = {
    "src/set_x.sh",
    "src/clear_x.sh",
    "src/link.sh",
    "src/gitlink.sh",
    "src/native_set.sh",
    "src/native_clear.sh",
}

# `import app` makes the run measure something: coverage must exist (R11).
MODE_TEST = """import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import app  @E402@


def git(*args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def test_changes_modes() -> None:
    assert app.VALUE == 1
    git("update-index", "--chmod=+x", "--", "src/set_x.sh")
    git("update-index", "--chmod=-x", "--", "src/clear_x.sh")
    blob = git("rev-parse", ":src/link.sh")
    git("update-index", "--cacheinfo", f"120000,{blob},src/link.sh")
    head = git("rev-parse", "HEAD")
    git("update-index", "--cacheinfo", f"160000,{head},src/gitlink.sh")
    if os.name == "nt":
        git("update-index", "--chmod=+x", "--", "src/native_set.sh")
        git("update-index", "--chmod=-x", "--", "src/native_clear.sh")
    else:
        os.chmod(ROOT / "src" / "native_set.sh", 0o755)
        os.chmod(ROOT / "src" / "native_clear.sh", 0o644)
    git("update-index", "--chmod=-x", "--", "src/same.sh")  # already not executable
    assert (ROOT / "src" / "read.sh").read_text(encoding="utf-8")
    (ROOT / "scratch.tmp").write_text("x", encoding="utf-8")
""".replace("@E402@", NOQA_E402)

QUIET_TEST = """import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import app  @E402@


def test_reads_only() -> None:
    assert app.VALUE == 1
    assert (ROOT / "src" / "read.sh").read_text(encoding="utf-8")
    (ROOT / "scratch.tmp").write_text("x", encoding="utf-8")
""".replace("@E402@", NOQA_E402)


def commit_scripts(repo: Repo, test_text: str) -> None:
    """Commit the scripts (the EXECUTABLE ones as 100755), the app and the test.

    On POSIX the disk modes are set before the single commit, so the working tree
    matches HEAD (a Linux checkout otherwise shows 100644 files that HEAD records as
    100755, and the snapshot rejects the fixture before any assertion runs). The index
    setup stays for every platform; on Windows it is the only way to record the mode.
    """
    files = {f"src/{name}": TEXT for name in (*REGULAR, *EXECUTABLE)}
    files |= {"src/app.py": "VALUE = 1\n", "tests/test_modes.py": test_text}
    for rel, content in files.items():
        repo.write(rel, content)
    if os.name != "nt":
        for name in REGULAR:
            os.chmod(repo.path / "src" / name, 0o644)
        for name in EXECUTABLE:
            os.chmod(repo.path / "src" / name, 0o755)
    git(repo.path, "add", "-A")
    for name in EXECUTABLE:
        git(repo.path, "update-index", "--chmod=+x", "--", f"src/{name}")
    git(repo.path, "commit", "-q", "-m", "executable scripts")
    for name in EXECUTABLE:
        listed = git(repo.path, "ls-files", "-s", "--", f"src/{name}").stdout
        assert listed.startswith("100755"), listed
    for name in REGULAR:
        listed = git(repo.path, "ls-files", "-s", "--", f"src/{name}").stdout
        assert listed.startswith("100644"), listed


def test_mode_changes_in_the_test_clone_fail_the_tests_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("modes-changed")
    commit_scripts(repo, MODE_TEST)

    result = run_gates(repo.path, only=["tests"])

    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False
    assert gate_result(result.report, "tests")["status"] == "fail", result.output
    modified = {
        item["path"]
        for item in gate_findings(result.report, "tests")
        if item["rule"] == "tests.modified_tree"
    }
    assert modified == CHANGED, f"tests.modified_tree named {sorted(modified)}"


def test_a_test_that_changes_no_mode_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Control: reading tracked files and writing an untracked scratch file leave every
    # tracked path as committed, so neither bytes nor modes may turn the run red.
    repo = new_repo("modes-quiet")
    commit_scripts(repo, QUIET_TEST)

    result = run_gates(repo.path, only=["tests"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] == "pass", result.output
    assert gate_findings(result.report, "tests") == []
