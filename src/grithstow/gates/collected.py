"""The tests gate's record of a pytest run: every collected test, and how it ended.

The gate chooses what is collected (OPTIONS) and loads its own plugin, pytest_record.py,
which leaves one record. Every collected test must have run and passed, and every tracked
test file must have had one; anything else is a finding. The record is written to a file
the gate made for this run, under a random name outside the temp folder of the tests. The
plugin takes the mark out of it when it starts and puts it back as the end of a complete
record, so a record that is missing, cut short or not the plugin's has no mark.
"""

from __future__ import annotations

import doctest
import fnmatch
import json
import os
import re
import secrets
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from grithstow.gates.checkout import Snapshot
from grithstow.gates.models import Finding

PLUGIN = Path(__file__).with_name("pytest_record.py")
# pytest's own defaults, whatever the tree says. The python_* patterns and testpaths are
# the plugin's part: the tree may add to those.
_NOT_RECURSED = "*.egg .* _darcs build CVS dist node_modules venv {arch}"
OPTIONS = (
    "-o",
    "addopts=",  # options of the tree must not deselect or hide anything
    "-o",
    f"norecursedirs={_NOT_RECURSED}",
    "-o",
    "collect_imported_tests=true",
)
_TEST_FILES = ("test_*.py", "*_test.py")
_DOCTESTS = "test*.txt"
# The options that the plugin must have found in force at every step.
_KEPT = ("python_files", "python_classes", "python_functions", "collect_imported_tests")
# The hooks that the plugin reports code of the tree for.
_DECIDING = frozenset(
    {
        "pytest_collect_file",
        "pytest_collectstart",
        "pytest_make_collect_report",
        "pytest_collectreport",
        "pytest_pycollect_makemodule",
        "pytest_pycollect_makeitem",
        "pytest_pyfunc_call",
    }
)
_PASSED = frozenset({"setup:passed", "call:passed", "teardown:passed"})
_FOREIGN = "foreign"  # an item, or a collector above it, is of a class of the tree
# How a test can end instead; the first that fits names the finding.
_ENDINGS = (
    ("refused", "tests.not_collected", "a test that pytest does not collect"),
    ("xpassed", "tests.xpassed", "a test that is marked as failing passes"),
    ("xfailed", "tests.xfailed", "a test is marked as failing"),
    ("skipped", "tests.skipped", "a test is skipped"),
    ("failed", "tests.failed", "a test fails"),
    ("deselected", "tests.deselected", "a test is deselected"),
    ("replaced", "tests.not_run", "code of the tree replaces how a test is run"),
    ("", "tests.not_run", "a collected test did not run to its end"),
)


@dataclass(frozen=True, slots=True)
class Record:
    """What the plugin wrote. Nothing in it is printed unless a tracked file says it."""

    tests: list[list[str]]  # file, name, then what happened
    skipped: list[list[str]]  # a file whose collection was skipped
    deciding: list[list[str]]  # file, hook
    options: dict[str, list[str]]


def _rows(value: object) -> list[list[str]]:
    """A list of rows of texts; ValueError for anything else."""
    if not isinstance(value, list):
        raise ValueError
    for row in cast("list[object]", value):
        if not isinstance(row, list) or not row:
            raise ValueError
        if not all(isinstance(cell, str) for cell in cast("list[object]", row)):
            raise ValueError
    return cast("list[list[str]]", value)


class Recorder:
    """A folder of the gate's own for one run: the plugin and the record it leaves."""

    def __init__(self, work: Path) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="", dir=work))
        self._mark = secrets.token_hex(16)
        self._name = f"gate_{secrets.token_hex(16)}"
        self._record = self.folder / f"{self._name}.json"
        (self.folder / f"{self._name}.py").write_bytes(PLUGIN.read_bytes())
        self._record.write_text(self._mark, encoding="utf-8")

    @property
    def options(self) -> tuple[str, ...]:
        return ("-p", self._name)

    @property
    def environment(self) -> dict[str, str]:
        return {"PYTHONPATH": str(self.folder)}

    def read(self) -> Record | None:
        """The record; None unless it is complete and its own."""
        try:
            data: object = json.loads(self._record.read_bytes().decode("utf-8"))
            if not isinstance(data, dict):
                return None
            found = cast("dict[str, object]", data)
            if found.get("end") != self._mark:
                return None
            tests = _rows(found.get("tests"))
            deciding = _rows(found.get("deciding"))
            if not all(len(row) >= 2 for row in (*tests, *deciding)):
                return None
            return Record(
                tests=tests,
                skipped=_rows(found.get("skipped")),
                deciding=deciding,
                options={row[0]: row[1:] for row in _rows(found.get("options"))},
            )
        except (OSError, ValueError, RecursionError):
            return None


def is_passed(row: list[str]) -> bool:
    return frozenset(row[2:]) - {_FOREIGN} == _PASSED


def _matches(path: Path, pattern: str) -> bool:
    """As pytest matches a file with a pattern of python_files."""
    pattern = pattern.replace("/", os.sep)
    if os.sep not in pattern:
        return fnmatch.fnmatch(path.name, pattern)
    if not os.path.isabs(pattern):
        pattern = f"*{os.sep}{pattern}"
    return fnmatch.fnmatch(str(path), pattern)


def _has_examples(data: bytes, encoding: str) -> bool:
    """Whether a text file has doctest examples; one that cannot be read has."""
    try:
        text = data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
        return "\0" in text or bool(doctest.DocTestParser().get_examples(text))
    except (LookupError, ValueError):
        return True


def _test_files(snapshot: Snapshot, clone: Path, record: Record) -> Iterator[str]:
    """Every tracked file that pytest takes for a test file."""
    patterns = {*_TEST_FILES, *record.options.get("python_files", ())}
    encodings = {"utf-8-sig", *record.options.get("doctest_encoding", ())}
    for rel, data in snapshot.tracked():
        path = clone / rel
        if path.suffix == ".py":
            matching = any(_matches(path, pattern) for pattern in patterns)
            if matching and path.name != "conftest.py":
                yield rel
        elif _matches(path, _DOCTESTS) and any(
            _has_examples(data, encoding) for encoding in encodings
        ):
            yield rel


def _words(snapshot: Snapshot) -> frozenset[str]:
    """Every word of the tracked Python files: what a test's name may be printed as."""
    return frozenset(
        word
        for path, data in snapshot.tracked()
        if path.endswith(".py")
        for word in re.findall(r"\w+", data.decode("utf-8", errors="replace"))
    )


def record_findings(
    record: Record, snapshot: Snapshot, clone: Path, failing: frozenset[str | None]
) -> list[Finding]:
    """What the record says against the run. `failing`: files already named so."""
    found: dict[Finding, None] = {}

    def add(rule: str, rel: str, message: str) -> None:
        path = snapshot.known(rel)
        found[Finding(rule=rule, path=path, line=None, message=message)] = None

    wrong = [row for row in record.tests if not is_passed(row)]
    words = _words(snapshot) if wrong else frozenset[str]()
    for rel, name, *events in wrong:
        kinds = {event.rpartition(":")[2] for event in events}
        rule, message = next(
            (rule, text) for kind, rule, text in _ENDINGS if kind in kinds or not kind
        )
        if rule == "tests.failed" and snapshot.known(rel) in failing:
            continue
        named = words.issuperset(name.split("::"))
        add(rule, rel, f"{message}: {name}" if named else message)
    for row in record.skipped:
        add("tests.skipped", row[0], "a test file or folder is skipped as a whole")
    for rel, hook, *_ in record.deciding:
        if hook in _DECIDING:
            message = f"code of the tree decides which tests there are or run ({hook})"
            add("tests.hook", rel, message)
    collected = {row[0] for row in record.tests if _FOREIGN not in row[2:]}
    for rel in _test_files(snapshot, clone, record):
        if rel not in collected:
            message = "a test file from which no test is collected"
            add("tests.not_collected", rel, message)
    if not record.options:
        add("tests.options", "", "pytest did not end its collection of the tests")
        return list(found)
    for name in _KEPT:
        if name in record.options.get("taken", ()):
            add("tests.options", "", f"the tree takes {name} away")
    if record.options.get("norecursedirs") != _NOT_RECURSED.split():
        add("tests.options", "", "the tree changes norecursedirs")
    for rel in record.options.get("testpaths", [""]):
        add("tests.options", rel, "the tree changes the arguments of pytest")
    return list(found)
