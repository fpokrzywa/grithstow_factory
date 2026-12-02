"""CV-fix A: what the tests gate makes of the record that its pytest plugin leaves.

Recorder.read gives a record only when the file is complete, the plugin's own and well
formed. record_findings turns a record into findings: a test that did not pass, a file
or folder skipped as a whole, code of the tree that decides what runs, a tracked test
file with no collected test, and options of the tree that narrow the collection.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from grithstow.gates.checkout import Entry, Snapshot
from grithstow.gates.collected import OPTIONS, Record, Recorder, record_findings
from grithstow.gates.models import Finding

RECURSED = next(item for item in OPTIONS if item.startswith("norecursedirs=")).split(
    "=", 1
)[1]
PASSED = ["setup:passed", "call:passed", "teardown:passed"]


def written(work: Path) -> tuple[Recorder, Path, str]:
    """A recorder, the file the plugin would write, and the mark it holds."""
    recorder = Recorder(work)
    (record_file,) = recorder.folder.glob("*.json")
    return recorder, record_file, record_file.read_text(encoding="utf-8")


def complete(mark: str, **parts: object) -> str:
    body: dict[str, object] = {
        "tests": [["tests/test_a.py", "test_one", *PASSED]],
        "skipped": [],
        "deciding": [],
        "options": [["testpaths"]],
        "end": mark,
    }
    body.update(parts)
    return json.dumps(body)


def test_a_fresh_recorder_has_no_record(tmp_path: Path) -> None:
    recorder, _file, _mark = written(tmp_path)

    assert recorder.read() is None


def test_a_complete_record_is_read_back(tmp_path: Path) -> None:
    recorder, file, mark = written(tmp_path)
    file.write_text(
        complete(mark, options=[["python_files", "a_*.py", "b_*.py"], ["testpaths"]]),
        encoding="utf-8",
    )

    record = recorder.read()

    assert record == Record(
        tests=[["tests/test_a.py", "test_one", *PASSED]],
        skipped=[],
        deciding=[],
        options={"python_files": ["a_*.py", "b_*.py"], "testpaths": []},
    )


def test_a_missing_record_file_is_none(tmp_path: Path) -> None:
    recorder, file, _mark = written(tmp_path)
    file.unlink()

    assert recorder.read() is None


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"[1, 2]",
        b"\xff\xfe not utf-8",
        b"[" * 200000,
        b"{unfinished",
    ],
    ids=["empty", "not-an-object", "not-utf8", "too-deep", "cut-short"],
)
def test_a_record_that_is_not_json_object_is_none(
    tmp_path: Path, content: bytes
) -> None:
    recorder, file, _mark = written(tmp_path)
    file.write_bytes(content)

    assert recorder.read() is None


def test_a_record_with_another_mark_is_none(tmp_path: Path) -> None:
    recorder, file, _mark = written(tmp_path)
    file.write_text(complete("0" * 32), encoding="utf-8")

    assert recorder.read() is None


BAD_PARTS: list[dict[str, object]] = [
    {"tests": "not a list"},
    {"tests": [[]]},
    {"tests": ["text"]},
    {"tests": [["tests/test_a.py", 7]]},
    {"tests": [["only-one-cell"]]},
    {"deciding": [["file-without-hook"]]},
    {"skipped": {"a": "b"}},
    {"options": [[]]},
    {"options": None},
]


@pytest.mark.parametrize(
    "part",
    BAD_PARTS,
    ids=[
        "tests-not-a-list",
        "empty-row",
        "row-not-a-list",
        "cell-not-text",
        "test-row-too-short",
        "deciding-row-too-short",
        "skipped-not-a-list",
        "empty-option-row",
        "no-options",
    ],
)
def test_a_record_with_a_malformed_part_is_none(
    tmp_path: Path, part: dict[str, object]
) -> None:
    recorder, file, mark = written(tmp_path)
    file.write_text(complete(mark, **part), encoding="utf-8")

    assert recorder.read() is None


def test_a_record_without_a_part_is_none(tmp_path: Path) -> None:
    recorder, file, mark = written(tmp_path)
    body = json.loads(complete(mark))
    del body["skipped"]
    file.write_text(json.dumps(body), encoding="utf-8")

    assert recorder.read() is None


# record_findings -----------------------------------------------------------------------


def snapshot(root: Path, files: dict[str, bytes]) -> Snapshot:
    entries = tuple(
        Entry(path=rel, mode="100644", sha=f"{index:040x}")
        for index, rel in enumerate(files)
    )
    return Snapshot(
        root=root,
        head="0" * 40,
        entries=entries,
        blobs={entry.sha: files[entry.path] for entry in entries},
        untracked={},
        disk={},
        index=b"",
        attributes=root,
    )


def clean(**options: list[str]) -> dict[str, list[str]]:
    return {"norecursedirs": RECURSED.split(), "testpaths": [], **options}


def record(
    tests: list[list[str]] | None = None,
    *,
    skipped: list[list[str]] | None = None,
    deciding: list[list[str]] | None = None,
    options: dict[str, list[str]] | None = None,
) -> Record:
    return Record(
        tests=[["tests/test_a.py", "test_one", *PASSED]] if tests is None else tests,
        skipped=skipped or [],
        deciding=deciding or [],
        options=clean() if options is None else options,
    )


TEST_FILE = b"def test_one() -> None:\n    assert True\n"


def findings(
    root: Path,
    data: Record,
    files: dict[str, bytes] | None = None,
    failing: frozenset[str | None] = frozenset(),
) -> list[tuple[str, str | None, str]]:
    tracked = {"tests/test_a.py": TEST_FILE} if files is None else files
    found = record_findings(data, snapshot(root, tracked), root, failing)
    return [(item.rule, item.path, item.message) for item in found]


def test_a_clean_record_has_no_finding(tmp_path: Path) -> None:
    assert findings(tmp_path, record()) == []


@pytest.mark.parametrize(
    ("events", "rule", "message"),
    [
        (["setup:passed", "call:skipped"], "tests.skipped", "a test is skipped"),
        (["setup:passed", "call:failed"], "tests.failed", "a test fails"),
        (
            ["setup:passed", "call:xfailed"],
            "tests.xfailed",
            "a test is marked as failing",
        ),
        (
            ["setup:passed", "call:xpassed"],
            "tests.xpassed",
            "a test that is marked as failing passes",
        ),
        (["deselected"], "tests.deselected", "a test is deselected"),
        (
            ["refused"],
            "tests.not_collected",
            "a test that pytest does not collect",
        ),
        (
            ["replaced"],
            "tests.not_run",
            "code of the tree replaces how a test is run",
        ),
        (
            ["setup:passed"],
            "tests.not_run",
            "a collected test did not run to its end",
        ),
    ],
)
def test_a_test_that_did_not_pass_is_named_by_how_it_ended(
    tmp_path: Path, events: list[str], rule: str, message: str
) -> None:
    row = ["tests/test_a.py", "test_one", *events]

    result = findings(tmp_path, record([row]))

    assert result == [(rule, "tests/test_a.py", f"{message}: test_one")]


def test_a_row_with_no_events_did_not_run_to_its_end(tmp_path: Path) -> None:
    result = findings(tmp_path, record([["tests/test_a.py", "test_one"]]))

    assert result == [
        (
            "tests.not_run",
            "tests/test_a.py",
            "a collected test did not run to its end: test_one",
        )
    ]


def test_a_test_name_that_is_no_word_of_the_tree_is_not_printed(
    tmp_path: Path,
) -> None:
    row = ["tests/test_a.py", "test_hidden[secret-value]", "call:failed"]

    result = findings(tmp_path, record([row]))

    assert result == [("tests.failed", "tests/test_a.py", "a test fails")]


def test_a_class_test_is_named_when_every_part_is_a_word_of_the_tree(
    tmp_path: Path,
) -> None:
    source = b"class TestThing:\n    def test_it(self) -> None:\n        pass\n"
    row = ["tests/test_a.py", "TestThing::test_it", "call:failed"]

    result = findings(tmp_path, record([row]), {"tests/test_a.py": source})

    assert result == [
        ("tests.failed", "tests/test_a.py", "a test fails: TestThing::test_it")
    ]


def test_a_failure_in_a_file_already_named_failing_is_not_repeated(
    tmp_path: Path,
) -> None:
    row = ["tests/test_a.py", "test_one", "call:failed"]

    result = findings(tmp_path, record([row]), failing=frozenset({"tests/test_a.py"}))

    assert result == []


def test_a_skip_is_still_named_in_a_file_already_named_failing(
    tmp_path: Path,
) -> None:
    row = ["tests/test_a.py", "test_one", "call:skipped"]

    result = findings(tmp_path, record([row]), failing=frozenset({"tests/test_a.py"}))

    assert [item[0] for item in result] == ["tests.skipped"]


def test_a_whole_file_skipped_is_a_finding_at_that_file(tmp_path: Path) -> None:
    result = findings(tmp_path, record(skipped=[["tests/test_a.py", "reason"]]))

    assert result == [
        (
            "tests.skipped",
            "tests/test_a.py",
            "a test file or folder is skipped as a whole",
        )
    ]


def test_a_deciding_hook_of_the_tree_is_a_finding_with_the_hook_named(
    tmp_path: Path,
) -> None:
    result = findings(
        tmp_path,
        record(deciding=[["tests/test_a.py", "pytest_collection_modifyitems"]]),
    )
    assert result == []

    result = findings(
        tmp_path, record(deciding=[["tests/test_a.py", "pytest_pyfunc_call"]])
    )
    assert result == [
        (
            "tests.hook",
            "tests/test_a.py",
            "code of the tree decides which tests there are or run "
            "(pytest_pyfunc_call)",
        )
    ]


def test_a_tracked_test_file_with_no_collected_test_is_a_finding(
    tmp_path: Path,
) -> None:
    files = {"tests/test_a.py": TEST_FILE, "tests/test_b.py": TEST_FILE}

    result = findings(tmp_path, record(), files)

    assert result == [
        (
            "tests.not_collected",
            "tests/test_b.py",
            "a test file from which no test is collected",
        )
    ]


def test_a_test_collected_only_from_a_foreign_class_does_not_count_as_collected(
    tmp_path: Path,
) -> None:
    row = ["tests/test_a.py", "test_one", *PASSED, "foreign"]

    result = findings(tmp_path, record([row]))

    assert [item[:2] for item in result] == [("tests.not_collected", "tests/test_a.py")]


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("tests/other_test.py", True),
        ("tests/conftest.py", False),
        ("tests/helper.py", False),
        ("tests/notes.txt", False),
    ],
)
def test_which_tracked_files_pytest_takes_for_test_files(
    tmp_path: Path, name: str, wanted: bool
) -> None:
    files = {"tests/test_a.py": TEST_FILE, name: b"VALUE = 1\n"}

    result = findings(tmp_path, record(), files)

    assert (name in {item[1] for item in result}) is wanted


def test_a_python_files_pattern_of_the_tree_adds_to_the_defaults(
    tmp_path: Path,
) -> None:
    files = {"tests/test_a.py": TEST_FILE, "tests/check_b.py": TEST_FILE}
    options = clean(python_files=["check_*.py"])

    result = findings(tmp_path, record(options=options), files)

    assert [item[1] for item in result] == ["tests/check_b.py"]


def test_a_python_files_pattern_with_a_folder_matches_the_path(tmp_path: Path) -> None:
    files = {
        "tests/test_a.py": TEST_FILE,
        "special/x.py": TEST_FILE,
        "other/x.py": TEST_FILE,
    }
    options = clean(python_files=["special/*.py"])

    result = findings(tmp_path, record(options=options), files)

    assert [item[1] for item in result] == ["special/x.py"]


def test_an_absolute_python_files_pattern_matches_the_whole_path(
    tmp_path: Path,
) -> None:
    files = {"tests/test_a.py": TEST_FILE, "abs/x.py": TEST_FILE, "abs/y.txt": b""}
    options = clean(python_files=[str(tmp_path / "abs" / "*.py")])

    result = findings(tmp_path, record(options=options), files)

    assert [item[1] for item in result] == ["abs/x.py"]


def test_a_doc_text_file_with_examples_is_a_test_file(tmp_path: Path) -> None:
    files = {
        "tests/test_a.py": TEST_FILE,
        "docs/test_with.txt": b">>> 1 + 1\n2\n",
        "docs/test_prose.txt": b"nothing to run here\n",
        "docs/notes.txt": b">>> 1 + 1\n2\n",
    }

    result = findings(tmp_path, record(), files)

    assert [item[1] for item in result] == ["docs/test_with.txt"]


def test_a_doc_text_file_with_crlf_examples_is_a_test_file(tmp_path: Path) -> None:
    files = {"tests/test_a.py": TEST_FILE, "docs/test_crlf.txt": b">>> 1\r\n1\r\n"}

    result = findings(tmp_path, record(), files)

    assert [item[1] for item in result] == ["docs/test_crlf.txt"]


def test_a_doc_text_file_that_cannot_be_read_counts_as_a_test_file(
    tmp_path: Path,
) -> None:
    files = {"tests/test_a.py": TEST_FILE, "docs/test_bad.txt": b"\xff\xfe\xfd"}

    result = findings(tmp_path, record(), files)

    assert [item[1] for item in result] == ["docs/test_bad.txt"]


def test_a_doc_text_file_with_a_nul_byte_counts_as_a_test_file(tmp_path: Path) -> None:
    files = {"tests/test_a.py": TEST_FILE, "docs/test_nul.txt": b"text\0more"}

    result = findings(tmp_path, record(), files)

    assert [item[1] for item in result] == ["docs/test_nul.txt"]


def test_a_doctest_encoding_the_tree_names_is_tried_too(tmp_path: Path) -> None:
    text = ">>> print('é')\né\n".encode("utf-16")
    files = {"tests/test_a.py": TEST_FILE, "docs/test_wide.txt": text}
    options = clean(doctest_encoding=["utf-16"])

    result = findings(tmp_path, record(options=options), files)

    assert [item[1] for item in result] == ["docs/test_wide.txt"]


def test_a_doctest_encoding_pytest_cannot_look_up_counts_as_examples(
    tmp_path: Path,
) -> None:
    files = {"tests/test_a.py": TEST_FILE, "docs/test_plain.txt": b"prose\n"}
    options = clean(doctest_encoding=["no-such-encoding"])

    result = findings(tmp_path, record(options=options), files)

    assert [item[1] for item in result] == ["docs/test_plain.txt"]


def test_a_record_without_options_means_collection_did_not_end(
    tmp_path: Path,
) -> None:
    result = findings(tmp_path, record(options={}))

    assert result == [
        ("tests.options", None, "pytest did not end its collection of the tests")
    ]


def test_options_the_tree_took_away_are_named_one_by_one(tmp_path: Path) -> None:
    options = clean(taken=["python_files", "collect_imported_tests", "other"])

    result = findings(tmp_path, record(options=options))

    assert [item[2] for item in result] == [
        "the tree takes python_files away",
        "the tree takes collect_imported_tests away",
    ]


def test_norecursedirs_changed_by_the_tree_is_a_finding(tmp_path: Path) -> None:
    result = findings(tmp_path, record(options=clean(norecursedirs=["only-this"])))

    assert result == [("tests.options", None, "the tree changes norecursedirs")]


def test_testpaths_in_the_tree_are_a_finding_at_each_path(tmp_path: Path) -> None:
    files = {"tests/test_a.py": TEST_FILE, "extra/readme.txt": b"hi\n"}

    result = findings(
        tmp_path,
        record(options=clean(testpaths=["extra/readme.txt", "elsewhere"])),
        files,
    )

    assert result == [
        (
            "tests.options",
            "extra/readme.txt",
            "the tree changes the arguments of pytest",
        ),
        ("tests.options", None, "the tree changes the arguments of pytest"),
    ]


def test_findings_are_not_repeated(tmp_path: Path) -> None:
    row = ["tests/test_a.py", "test_one", "call:skipped"]

    result = record_findings(
        record([row, row]),
        snapshot(tmp_path, {"tests/test_a.py": TEST_FILE}),
        tmp_path,
        frozenset(),
    )

    assert result == [
        Finding(
            rule="tests.skipped",
            path="tests/test_a.py",
            line=None,
            message="a test is skipped: test_one",
        )
    ]
