"""S0-1 B3: the gates certify the commit, not a checkout that tests can write to.

PR tests run in a throwaway export of HEAD, never in the checkout. A test that edits a
tracked file must not change what the report describes, and a dirty tracked tree is an
error. The fixture project below has a test that edits a tracked source file.
"""

from __future__ import annotations

from collections.abc import Callable

from repo_support import NOQA_E402, GateRun, Repo, gate_result
from s01_support import commit_files

EDITING_TEST = """from pathlib import Path


def test_edits_a_tracked_source_file() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "app.py"
    source.write_text("VALUE = 2\\n", encoding="utf-8")
"""

# Changed for S0-1 R11: a passing run must leave coverage data, so the test imports the
# code it covers (the old fixture never touched src and passed with "no coverage data").
PASSING_TEST = """import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import app  @E402@


def test_ok() -> None:
    assert app.VALUE == 1
""".replace("@E402@", NOQA_E402)


def test_a_test_that_edits_a_tracked_file_cannot_pass_the_tests_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("edit-tracked")
    commit_files(
        repo,
        {"src/app.py": "VALUE = 1\n", "tests/test_edits.py": EDITING_TEST},
    )

    result = run_gates(repo.path, only=["tests"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] != "pass", result.output
    assert result.report["passed"] is False
    assert (repo.path / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_dirty_tracked_tree_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("dirty-tracked")
    commit_files(repo, {"clean.py": "value = 1\n"})
    (repo.path / "clean.py").write_text("value = 2\n", encoding="utf-8")

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False
    assert gate_result(result.report, "forbidden_source")["status"] != "pass"


def test_clean_tree_with_passing_tests_passes_and_is_left_untouched(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("clean-tests")
    commit_files(
        repo,
        {"src/app.py": "VALUE = 1\n", "tests/test_ok.py": PASSING_TEST},
    )

    result = run_gates(repo.path, only=["tests"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "tests")["status"] == "pass", result.output
    assert (repo.path / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
