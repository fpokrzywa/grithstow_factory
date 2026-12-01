"""S0-8 criterion B (coverage): per-file coverage of touched src files against base.

A touched src file whose line coverage drops against its base version is a finding; a new
src file below 80% is a finding; a file the diff does not touch is never judged, however
low its coverage. Real pytest and coverage run on small scratch trees (the tests gate with
the real interpreter): the numbers come from the tool, not from a fake.

Assumptions G5 and G8 (s08_support.py): the finding has "coverage" in its rule, names the
file in `path`, and is held by the `tests` gate.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from repo_support import Repo, git
from s01_support import commit_files
from s08_support import (
    describe,
    gate_environment,
    local_report,
    named_at,
    result_of,
    text_without_paths,
)

from grithstow.gates.models import GateReport, GateStatus

TESTS_PRELUDE = """import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

"""


def module_source(functions: int) -> str:
    return "".join(
        f"def f{n}() -> int:\n    return {n}\n\n\n" for n in range(functions)
    )


def calls_source(*imports: tuple[str, int]) -> str:
    """A test that imports each module and calls its first `n` functions."""
    lines = [TESTS_PRELUDE]
    lines += [f"import {name}\n" for name, _ in imports]
    lines.append("\n\ndef test_calls() -> None:\n")
    for name, calls in imports:
        lines += [f"    assert {name}.f{n}() == {n}\n" for n in range(calls)]
    lines.append("    assert True\n")
    return "".join(lines)


def run_pair(
    tmp_path_factory: pytest.TempPathFactory,
    name: str,
    base_files: Mapping[str, str],
    head_files: Mapping[str, str],
) -> GateReport:
    path = tmp_path_factory.mktemp(name)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    commit_files(repo, base_files)
    base = repo.head()
    commit_files(repo, head_files)
    with gate_environment():
        return local_report(path, base, only=["tests"])


def coverage_findings(report: GateReport, path: str) -> list[str]:
    return [
        found.rule
        for found in named_at(result_of(report, "tests").findings, path, None)
        if "coverage" in found.rule
    ]


@pytest.fixture(scope="module")
def dropped(tmp_path_factory: pytest.TempPathFactory) -> GateReport:
    # app.py is fully covered at base; the diff adds a function no test calls.
    return run_pair(
        tmp_path_factory,
        "cov-drop",
        {
            "src/app.py": module_source(4),
            "tests/test_app.py": calls_source(("app", 4)),
        },
        {
            "src/app.py": module_source(8),
            "tests/test_app.py": calls_source(("app", 4)),
        },
    )


@pytest.fixture(scope="module")
def new_and_untouched(tmp_path_factory: pytest.TempPathFactory) -> GateReport:
    # lowcov.py is at about 60% and untouched. newlow.py is new and at about 60%. newgood.py is new
    # and fully covered. app.py is touched and keeps its coverage.
    base_tests = calls_source(("app", 4), ("lowcov", 1))
    head_tests = calls_source(("app", 4), ("lowcov", 1), ("newlow", 1), ("newgood", 4))
    return run_pair(
        tmp_path_factory,
        "cov-new",
        {
            "src/app.py": module_source(4),
            "src/lowcov.py": module_source(4),
            "tests/test_app.py": base_tests,
        },
        {
            "src/app.py": module_source(4) + "# a touched line\n",
            "src/newlow.py": module_source(4),
            "src/newgood.py": module_source(4),
            "tests/test_app.py": head_tests,
        },
    )


@pytest.fixture(scope="module")
def raised(tmp_path_factory: pytest.TempPathFactory) -> GateReport:
    # app.py is at 50% at base and the diff adds a test for the rest: coverage rises.
    return run_pair(
        tmp_path_factory,
        "cov-raise",
        {
            "src/app.py": module_source(4),
            "tests/test_app.py": calls_source(("app", 2)),
        },
        {
            "src/app.py": module_source(4),
            "tests/test_app.py": calls_source(("app", 4)),
        },
    )


def test_a_touched_file_whose_coverage_drops_is_a_finding(dropped: GateReport) -> None:
    tests_gate = result_of(dropped, "tests")
    assert tests_gate.status is GateStatus.FAIL, describe(dropped)
    assert coverage_findings(dropped, "src/app.py"), describe(dropped)
    assert dropped.passed is False


def test_a_coverage_finding_gives_no_numbers_of_other_files_or_code(
    dropped: GateReport,
) -> None:
    assert "return" not in text_without_paths(dropped)


def test_a_new_file_below_eighty_percent_is_a_finding(
    new_and_untouched: GateReport,
) -> None:
    assert coverage_findings(new_and_untouched, "src/newlow.py"), describe(
        new_and_untouched
    )
    assert result_of(new_and_untouched, "tests").status is GateStatus.FAIL


def test_a_new_file_at_or_above_eighty_percent_is_not_judged(
    new_and_untouched: GateReport,
) -> None:
    assert not coverage_findings(new_and_untouched, "src/newgood.py")


def test_a_touched_file_that_keeps_its_coverage_is_not_a_finding(
    new_and_untouched: GateReport,
) -> None:
    assert not coverage_findings(new_and_untouched, "src/app.py")


def test_an_untouched_file_is_never_judged_however_low_its_coverage(
    new_and_untouched: GateReport,
) -> None:
    assert not coverage_findings(new_and_untouched, "src/lowcov.py")


def test_a_touched_file_whose_coverage_rises_passes_the_tests_gate(
    raised: GateReport,
) -> None:
    assert result_of(raised, "tests").status is GateStatus.PASS, describe(raised)
    assert not coverage_findings(raised, "src/app.py")
