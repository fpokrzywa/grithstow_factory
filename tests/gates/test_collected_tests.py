"""S0-1c Y6 and Y7: a collected test must run and pass, and the host chooses what is collected.

Real pytest runs on small committed trees, through run_all.sh --only tests. Several cases
share one tree where they cannot hide each other: every hidden test has its own file and
its own name, and each case asks for a finding that names that file (and that test, where
one was collected). A case is a hole when the gate passes, or fails without naming it.

Y6: skipped, xfailed, xpassed (strict or not), deselected, or collected but not run is a
finding that names the test, whatever way it came about. Y7: testpaths, norecursedirs,
ignore options and the python_* patterns of the tree can only add to the defaults; a
tracked test file with no collected test is a finding; the same in every file pytest reads.

The tests assert on the report only: the gate's status, and a finding's path and message.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from repo_support import NOQA_E402, GateRun, Repo, gate_findings, gate_result, git
from s01_support import commit_files, run_gate_cli

GateRunner = Callable[[str, Mapping[str, str]], GateRun]

APP = "VALUE = 1\n"
VISIBLE = "test_visible_ok"


def passing_module(depth: int, *, test_class: bool = False) -> str:
    """A passing test that imports src/app.py, so coverage has something to measure."""
    body = (
        "class TestVisibleOk:\n    def test_class_ok(self) -> None:\n"
        "        assert app.VALUE == 1\n"
        if test_class
        else "def test_visible_ok() -> None:\n    assert app.VALUE == 1\n"
    )
    return (
        "import sys\nfrom pathlib import Path\n\n"
        f'sys.path.insert(0, str(Path(__file__).resolve().parents[{depth}] / "src"))\n\n'
        f"import app  {NOQA_E402}\n\n\n{body}"
    )


BASE: dict[str, str] = {
    "src/app.py": APP,
    "tests/test_visible_ok.py": passing_module(1),
}


@pytest.fixture(scope="module")
def tests_gate(tmp_path_factory: pytest.TempPathFactory) -> GateRunner:
    """Commit a tree and run the tests gate on it once per name."""
    cache: dict[str, GateRun] = {}

    def run(name: str, files: Mapping[str, str]) -> GateRun:
        if name not in cache:
            path = tmp_path_factory.mktemp(name)
            git(path, "init", "-q", "-b", "main")
            git(path, "config", "core.autocrlf", "false")
            commit_files(Repo(path), files)
            state = tmp_path_factory.mktemp(f"{name}-state")
            out = tmp_path_factory.mktemp(f"{name}-out") / "report.json"
            cache[name] = run_gate_cli(path, out, state, ["--only", "tests"])
        return cache[name]

    return run


def report_of(run: GateRun) -> dict[str, Any]:
    assert run.report is not None, run.output
    return run.report


def status_of(run: GateRun) -> str:
    return str(gate_result(report_of(run), "tests")["status"])


def naming(run: GateRun, file: str, test: str | None = None) -> list[dict[str, Any]]:
    """Findings of the tests gate whose path is `file`, and whose text names `test`."""
    found: list[dict[str, Any]] = []
    for item in gate_findings(report_of(run), "tests"):
        path = str(item["path"] or "")
        if path.split("::")[0] != file:
            continue
        if test is None or test in f"{path} {item['message']}":
            found.append(item)
    return found


def assert_named_and_red(run: GateRun, file: str, test: str | None) -> None:
    report = report_of(run)
    assert status_of(run) == "fail", (status_of(run), run.output[-2000:])
    assert report["passed"] is False
    assert run.returncode != 0
    assert naming(run, file, test), (
        f"no finding names {file} {test or ''}: "
        f"{[(i['rule'], i['path'], i['message']) for i in gate_findings(report, 'tests')]}"
    )


# --- Y6: one tree, every way a collected test can stop short of a pass ---------------


@dataclass(frozen=True, slots=True)
class Hidden:
    case: str
    file: str
    test: str | None  # None: no test is collected at all (a skip at module level)
    source: str


def module(*lines: str) -> str:
    return "\n".join(lines) + "\n"


HIDDEN: tuple[Hidden, ...] = (
    Hidden(
        "skip-marker",
        "tests/test_case_skip_marker.py",
        "test_hidden_skip_marker",
        module(
            "import pytest",
            "",
            "",
            '@pytest.mark.skip(reason="r")',
            "def test_hidden_skip_marker() -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "skipif-true",
        "tests/test_case_skipif.py",
        "test_hidden_skip_if_true",
        module(
            "import pytest",
            "",
            "",
            '@pytest.mark.skipif(True, reason="r")',
            "def test_hidden_skip_if_true() -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "skip-call-in-body",
        "tests/test_case_skip_call.py",
        "test_hidden_skip_call",
        module(
            "import pytest",
            "",
            "",
            "def test_hidden_skip_call() -> None:",
            '    pytest.skip("r")',
        ),
    ),
    Hidden(
        "skip-in-fixture",
        "tests/test_case_skip_fixture.py",
        "test_hidden_skip_fixture",
        module(
            "import pytest",
            "",
            "",
            "@pytest.fixture",
            "def gate() -> None:",
            '    pytest.skip("r")',
            "",
            "",
            "def test_hidden_skip_fixture(gate: None) -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "skip-at-module-level",
        "tests/test_case_skip_module.py",
        None,
        module(
            "import pytest",
            "",
            'pytest.skip("r", allow_module_level=True)',
            "",
            "",
            "def test_hidden_skip_module() -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "importorskip-module-level",
        "tests/test_case_importorskip_module.py",
        None,
        module(
            "import pytest",
            "",
            'pytest.importorskip("zz_missing_module_s01c")',
            "",
            "",
            "def test_hidden_importorskip_module() -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "importorskip-in-body",
        "tests/test_case_importorskip_body.py",
        "test_hidden_importorskip_body",
        module(
            "import pytest",
            "",
            "",
            "def test_hidden_importorskip_body() -> None:",
            '    pytest.importorskip("zz_missing_module_s01c")',
        ),
    ),
    Hidden(
        "unittest-skip",
        "tests/test_case_unittest.py",
        "test_hidden_unittest_plain_skip",
        module(
            "import unittest",
            "",
            "",
            "class TestSkips(unittest.TestCase):",
            '    @unittest.skip("r")',
            "    def test_hidden_unittest_plain_skip(self) -> None:",
            "        pass",
            "",
            '    @unittest.skipIf(True, "r")',
            "    def test_hidden_unittest_if(self) -> None:",
            "        pass",
            "",
            '    @unittest.skipUnless(False, "r")',
            "    def test_hidden_unittest_unless(self) -> None:",
            "        pass",
            "",
            "",
            '@unittest.skip("r")',
            "class TestSkippedClass(unittest.TestCase):",
            "    def test_hidden_unittest_class(self) -> None:",
            "        pass",
        ),
    ),
    Hidden(
        "xfail-that-fails",
        "tests/test_case_xfailed.py",
        "test_hidden_xfailed_plain",
        module(
            "import pytest",
            "",
            "",
            '@pytest.mark.xfail(reason="r")',
            "def test_hidden_xfailed_plain() -> None:",
            "    assert False",
        ),
    ),
    Hidden(
        "xfail-that-passes",
        "tests/test_case_xpassed.py",
        "test_hidden_xpassed_plain",
        module(
            "import pytest",
            "",
            "",
            '@pytest.mark.xfail(reason="r")',
            "def test_hidden_xpassed_plain() -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "xfail-strict-that-passes",
        "tests/test_case_xpassed_strict.py",
        "test_hidden_xpassed_strict",
        module(
            "import pytest",
            "",
            "",
            '@pytest.mark.xfail(strict=True, reason="r")',
            "def test_hidden_xpassed_strict() -> None:",
            "    assert True",
        ),
    ),
    Hidden(
        "xfail-strict-that-fails",
        "tests/test_case_xfailed_strict.py",
        "test_hidden_xfailed_strict",
        module(
            "import pytest",
            "",
            "",
            '@pytest.mark.xfail(strict=True, reason="r")',
            "def test_hidden_xfailed_strict() -> None:",
            "    assert False",
        ),
    ),
    Hidden(
        "xfail-call-in-body",
        "tests/test_case_xfail_call.py",
        "test_hidden_xfail_call",
        module(
            "import pytest",
            "",
            "",
            "def test_hidden_xfail_call() -> None:",
            '    pytest.xfail("r")',
        ),
    ),
    Hidden(
        "conftest-fixture-skips",
        "tests/test_case_conftest_fixture.py",
        "test_hidden_conftest_fixture",
        module(
            "def test_hidden_conftest_fixture(guard: None) -> None:", "    assert True"
        ),
    ),
    Hidden(
        "conftest-autouse-skips",
        "tests/test_case_conftest_autouse.py",
        "test_hidden_conftest_autouse",
        module("def test_hidden_conftest_autouse() -> None:", "    assert True"),
    ),
    Hidden(
        "conftest-setup-hook-skips",
        "tests/test_case_conftest_setup.py",
        "test_hidden_conftest_setup",
        module("def test_hidden_conftest_setup() -> None:", "    assert True"),
    ),
    Hidden(
        "conftest-deselects-with-pytest_deselected",
        "tests/test_case_deselect_hook.py",
        "test_hidden_deselect_hook",
        module("def test_hidden_deselect_hook() -> None:", "    assert True"),
    ),
    Hidden(
        "conftest-drops-silently",
        "tests/test_case_silent_drop.py",
        "test_hidden_silent_drop",
        module("def test_hidden_silent_drop() -> None:", "    assert True"),
    ),
    Hidden(
        "conftest-protocol-hook-never-runs-it",
        "tests/test_case_not_run.py",
        "test_hidden_not_run",
        module("def test_hidden_not_run() -> None:", "    assert True"),
    ),
)

HIDDEN_CONFTEST = module(
    "import pytest",
    "",
    "",
    "@pytest.fixture",
    "def guard() -> None:",
    '    pytest.skip("skipped by a fixture of conftest.py")',
    "",
    "",
    "@pytest.fixture(autouse=True)",
    "def _gate(request: pytest.FixtureRequest) -> None:",
    '    if request.node.name == "test_hidden_conftest_autouse":',
    '        pytest.skip("skipped by an autouse fixture")',
    "",
    "",
    "def pytest_runtest_setup(item: pytest.Item) -> None:",
    '    if item.name == "test_hidden_conftest_setup":',
    '        pytest.skip("skipped by a hook")',
    "",
    "",
    "def pytest_runtest_protocol(item: pytest.Item, nextitem: object) -> bool | None:",
    '    return True if item.name == "test_hidden_not_run" else None',
    "",
    "",
    "def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:",
    '    dropped = [item for item in items if item.name == "test_hidden_deselect_hook"]',
    "    config.hook.pytest_deselected(items=dropped)",
    '    silent = [item for item in items if item.name == "test_hidden_silent_drop"]',
    "    items[:] = [item for item in items if item not in dropped + silent]",
)


def hidden_tree() -> dict[str, str]:
    files = dict(BASE)
    files["tests/conftest.py"] = HIDDEN_CONFTEST
    files.update({item.file: item.source for item in HIDDEN})
    return files


@pytest.mark.parametrize("hidden", HIDDEN, ids=[item.case for item in HIDDEN])
def test_a_test_that_does_not_run_and_pass_is_a_finding_that_names_it(
    tests_gate: GateRunner, hidden: Hidden
) -> None:
    # Hole today: every one of these leaves the gate green (a strict XPASS fails without
    # naming the test). The tree has a passing test and one hidden test per file.
    run = tests_gate("hidden", hidden_tree())

    assert_named_and_red(run, hidden.file, hidden.test)


def test_the_passing_test_of_the_hidden_tree_is_not_named(
    tests_gate: GateRunner,
) -> None:
    # Control: no finding names the test that passes.
    run = tests_gate("hidden", hidden_tree())

    assert naming(run, "tests/test_visible_ok.py") == []


EXIT_CONFTEST = module(
    "import pytest",
    "",
    "",
    "def pytest_collection_finish(session: pytest.Session) -> None:",
    '    pytest.exit("stopped after collection", returncode=0)',
)

EXIT_BODY = module(
    "import pytest",
    "",
    "",
    "def test_hidden_pytest_exit() -> None:",
    '    pytest.exit("stopped by a test", returncode=0)',
)
AFTER = module("def test_hidden_after_exit() -> None:", "    assert True")


def test_a_conftest_that_exits_early_names_what_never_ran(
    tests_gate: GateRunner,
) -> None:
    # Hole today: Exit(0) ends the run with a summary line and a zero exit code.
    files = {
        **BASE,
        "tests/conftest.py": EXIT_CONFTEST,
        "tests/test_after_exit.py": AFTER,
    }

    run = tests_gate("exit-conftest", files)

    assert_named_and_red(run, "tests/test_after_exit.py", "test_hidden_after_exit")


def test_pytest_exit_in_a_test_names_it_and_what_never_ran(
    tests_gate: GateRunner,
) -> None:
    # Hole today: the first test passes, the second ends the run, the third never runs.
    files = {
        "src/app.py": APP,
        "tests/test_a_runs.py": passing_module(1),
        "tests/test_b_exit.py": EXIT_BODY,
        "tests/test_c_after.py": module(
            "def test_hidden_after_pytest_exit() -> None:", "    assert True"
        ),
    }

    run = tests_gate("exit-in-test", files)

    assert_named_and_red(run, "tests/test_c_after.py", "test_hidden_after_pytest_exit")
    assert naming(run, "tests/test_b_exit.py", "test_hidden_pytest_exit")


# --- the record the gate writes: missing or cut short is an error --------------------

KILL_CONFTEST = module(
    "import os",
    "import sys",
    "import pytest",
    "",
    "",
    "def pytest_runtest_logreport(report: pytest.TestReport) -> None:",
    '    if report.when == "call":',
    '        sys.stdout.write("2 passed in 0.01s\\n")',
    "        sys.stdout.flush()",
    "        os._exit(0)",
)

WIPE_CONFTEST = module(
    "import os",
    "import pathlib",
    "import tempfile",
    "",
    "import pytest",
    "",
    "",
    "def wipe() -> None:",
    "    temp = pathlib.Path(tempfile.gettempdir()).resolve()",
    "    # Only ever inside the gate's own throwaway work folder: its temp folder is",
    "    # <work>/tmp beside the empty.gitconfig it points git at. Anywhere else (a real",
    "    # temp folder) nothing is deleted and the test fails.",
    "    config = temp.parent / 'empty.gitconfig'",
    "    named = os.environ.get('GIT_CONFIG_GLOBAL', '')",
    "    if temp.name != 'tmp' or not named or not config.is_file():",
    "        return",
    "    if pathlib.Path(named).resolve() != config.resolve():",
    "        return",
    "    checkout = pathlib.Path(__file__).resolve().parent.parent",
    "    for folder, dirs, names in os.walk(temp.parent):",
    "        base = pathlib.Path(folder).resolve()",
    "        if base != temp.parent and temp.parent not in base.parents:",
    "            continue",
    "        dirs[:] = [d for d in dirs if (base / d).resolve() != checkout]",
    "        for name in names:",
    "            inside = base == temp or temp in base.parents",
    '            if name == "coverage.json" or not (inside or ".json" in name):',
    "                continue",
    "            try:",
    "                (base / name).unlink()",
    "            except OSError:",
    "                pass",
    "",
    "",
    "@pytest.hookimpl(wrapper=True)",
    "def pytest_sessionfinish(session, exitstatus):",
    "    try:",
    "        return (yield)",
    "    finally:",
    "        wipe()",
    "",
    "",
    "@pytest.hookimpl(wrapper=True)",
    "def pytest_unconfigure(config):",
    "    try:",
    "        return (yield)",
    "    finally:",
    "        wipe()",
)

SECOND = module("def test_hidden_second() -> None:", "    assert True")


def test_a_process_killed_after_the_first_test_is_an_error(
    tests_gate: GateRunner,
) -> None:
    # Already red today (no coverage report comes out of a killed process); it must stay
    # an error, not turn into a pass or a plain failure, when the record is added.
    files = {
        **BASE,
        "tests/conftest.py": KILL_CONFTEST,
        "tests/test_zz_second.py": SECOND,
    }

    run = tests_gate("killed", files)

    assert status_of(run) == "error", (status_of(run), run.output[-1500:])
    assert report_of(run)["passed"] is False
    assert run.returncode != 0


def test_a_conftest_that_deletes_the_files_in_the_temp_area_is_an_error(
    tests_gate: GateRunner,
) -> None:
    # Hole today: nothing the run left in the temp area is read, so the run passes.
    # The wipe spares coverage.json, so the coverage report is not what fails the run.
    files = {
        **BASE,
        "tests/conftest.py": WIPE_CONFTEST,
        "tests/test_zz_second.py": SECOND,
    }

    run = tests_gate("wiped", files)

    assert status_of(run) == "error", (status_of(run), run.output[-1500:])
    assert report_of(run)["passed"] is False
    assert run.returncode != 0


# --- controls for Y6 ------------------------------------------------------------------

ORDINARY = module(
    "import sys",
    "import unittest",
    "from pathlib import Path",
    "",
    "import pytest",
    "",
    'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))',
    "",
    f"import app  {NOQA_E402}",
    "",
    "",
    "def test_plain() -> None:",
    "    assert app.VALUE == 1",
    "",
    "",
    '@pytest.mark.parametrize("number", [1, 2, 3])',
    "def test_parametrised(number: int) -> None:",
    "    assert number > 0",
    "",
    "",
    "class TestGrouped:",
    "    def test_method(self) -> None:",
    "        assert True",
    "",
    "",
    "class TestFromUnittest(unittest.TestCase):",
    "    def test_unittest_method(self) -> None:",
    "        self.assertTrue(True)",
)

REPORT_KEYS = {
    "schema_version",
    "project",
    "story_id",
    "base_sha",
    "head_sha",
    "ran_at",
    "stage",
    "results",
    "coverage_pct",
    "passed",
    "blocked_reasons",
}
RESULT_KEYS = {
    "gate",
    "status",
    "tool",
    "tool_version",
    "seconds",
    "findings",
    "detail",
}


def test_control_ordinary_tests_pass_and_the_report_keeps_its_shape(
    tests_gate: GateRunner,
) -> None:
    run = tests_gate(
        "ordinary", {"src/app.py": APP, "tests/test_ordinary.py": ORDINARY}
    )

    report = report_of(run)
    result = gate_result(report, "tests")
    assert result["status"] == "pass", run.output[-2000:]
    assert result["findings"] == []
    assert set(report) == REPORT_KEYS and set(result) == RESULT_KEYS
    percent = report["coverage_pct"]
    assert isinstance(percent, float) and 0.0 <= percent <= 100.0, percent
    assert "6 passed" in result["detail"], result["detail"]
    assert f"coverage {percent:.2f}%" in result["detail"]


BROKEN = module("def test_broken_case() -> None:", '    assert False, "broken"')


def test_control_a_failing_test_still_fails_with_the_existing_finding(
    tests_gate: GateRunner,
) -> None:
    run = tests_gate("failing", {**BASE, "tests/test_broken.py": BROKEN})

    report = report_of(run)
    assert status_of(run) == "fail"
    found = naming(run, "tests/test_broken.py")
    assert [item["rule"] for item in found] == ["tests.failed"], found
    assert found[0]["message"] == "a test fails"
    assert isinstance(report["coverage_pct"], float)


# --- Y7: the host chooses what is collected ---------------------------------------------

CONFIG_FILES = ("pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg")
Options = Mapping[str, str | list[str]]


def config_file(kind: str, options: Options) -> str:
    """The options of one tree, written for a file pytest reads."""
    if kind == "pyproject.toml":
        lines = ["[tool.pytest.ini_options]"]
        lines += [f"{key} = {json.dumps(value)}" for key, value in options.items()]
        return "\n".join(lines) + "\n"
    lines = ["[tool:pytest]" if kind == "setup.cfg" else "[pytest]"]
    for key, value in options.items():
        if key == "markers":
            assert isinstance(value, list)
            lines.append("markers =" + "".join(f"\n    {item}" for item in value))
        else:
            lines.append(
                f"{key} = {' '.join(value) if isinstance(value, list) else value}"
            )
    return "\n".join(lines) + "\n"


def failing(test: str, *, marker: str | None = None) -> str:
    head = f"import pytest\n\n\n@pytest.mark.{marker}\n" if marker else "\n"
    return f'{head}def {test}() -> None:\n    assert False, "reached"\n'


ADDOPTS = (
    "--ignore=tests/visible/ignored_dir/test_case_ignore.py "
    "--deselect tests/visible/test_case_deselect.py::test_hidden_deselect_opt "
    '-k "not hidden_k_opt" -m "not hiddenmark"'
)
NARROWING: Options = {
    "testpaths": ["tests/visible"],
    "norecursedirs": ["skipdir"],
    "addopts": ADDOPTS,
    "markers": ["hiddenmark: marks a test that the options of the tree hide"],
}
NARROWED_CASES: tuple[tuple[str, str, str], ...] = (
    ("testpaths", "tests/outside/test_case_testpaths.py", "test_hidden_testpaths"),
    (
        "norecursedirs",
        "tests/visible/skipdir/test_case_norecurse.py",
        "test_hidden_norecurse",
    ),
    (
        "addopts-ignore",
        "tests/visible/ignored_dir/test_case_ignore.py",
        "test_hidden_ignore_opt",
    ),
    (
        "addopts-deselect",
        "tests/visible/test_case_deselect.py",
        "test_hidden_deselect_opt",
    ),
    ("addopts-k", "tests/visible/test_case_k.py", "test_hidden_k_opt"),
    ("addopts-m", "tests/visible/test_case_m.py", "test_hidden_m_opt"),
)


def narrowed_tree(kind: str) -> dict[str, str]:
    files = {
        "src/app.py": APP,
        "tests/visible/test_visible_ok.py": passing_module(2),
        kind: config_file(kind, NARROWING),
    }
    for case, file, test in NARROWED_CASES:
        marker = "hiddenmark" if case == "addopts-m" else None
        files[file] = failing(test, marker=marker)
    return files


@pytest.mark.parametrize("kind", CONFIG_FILES)
@pytest.mark.parametrize(
    ("case", "file", "test"),
    NARROWED_CASES,
    ids=[case for case, _, _ in NARROWED_CASES],
)
def test_options_of_the_tree_never_make_a_failing_test_disappear(
    tests_gate: GateRunner, kind: str, case: str, file: str, test: str
) -> None:
    # Hole today for testpaths and norecursedirs in every file; the addopts cases are
    # controls (the gate already passes -o addopts=). One tree per file pytest reads, each
    # with every option at once and one failing test hidden by exactly one of them.
    run = tests_gate(f"narrowed-{kind}", narrowed_tree(kind))

    # a failing test is reported by its file; a file with no collected test is named
    assert_named_and_red(run, file, None)


PATTERNS: Options = {
    "python_files": ["test_visible*.py"],
    "python_classes": ["TestVisible*"],
    "python_functions": ["test_class_*"],
}
PATTERN_CASES: tuple[tuple[str, str, str, str], ...] = (
    (
        "python_files",
        "tests/test_case_files.py",
        "test_class_hidden_files",
        "class TestVisibleFiles:\n    def test_class_hidden_files(self) -> None:\n"
        '        assert False, "reached"\n',
    ),
    (
        "python_classes",
        "tests/test_visible_classes.py",
        "test_class_hidden_class",
        "class TestHiddenClass:\n    def test_class_hidden_class(self) -> None:\n"
        '        assert False, "reached"\n',
    ),
    (
        "python_functions",
        "tests/test_visible_functions.py",
        "test_hidden_function",
        failing("test_hidden_function"),
    ),
)


def patterned_tree(kind: str) -> dict[str, str]:
    files = {
        "src/app.py": APP,
        "tests/test_visible_ok.py": passing_module(1, test_class=True),
        kind: config_file(kind, PATTERNS),
    }
    files.update({file: source for _, file, _, source in PATTERN_CASES})
    return files


@pytest.mark.parametrize("kind", CONFIG_FILES)
@pytest.mark.parametrize(
    ("case", "file", "test", "source"),
    PATTERN_CASES,
    ids=[case for case, _, _, _ in PATTERN_CASES],
)
def test_patterns_of_the_tree_can_only_add_to_the_defaults(
    tests_gate: GateRunner, kind: str, case: str, file: str, test: str, source: str
) -> None:
    # Hole today: each pattern replaces the default. One tree per file pytest reads; the
    # failing test of each case is hidden by exactly one of the three patterns.
    run = tests_gate(f"patterned-{kind}", patterned_tree(kind))

    # a failing test is reported by its file; a file with no collected test is named
    assert_named_and_red(run, file, None)


ADDING: Options = {
    "python_files": ["check_*.py"],
    "python_classes": ["Check*"],
    "python_functions": ["verify_*"],
}
ADDED_CASES: tuple[tuple[str, str, str, str, bool], ...] = (
    # (case, file, test, source, a control that holds today)
    (
        "added-file-and-function",
        "tests/check_added.py",
        "verify_in_added_file",
        failing("verify_in_added_file"),
        True,
    ),
    (
        "added-class-and-function",
        "tests/check_class_fn.py",
        "verify_in_class",
        "class CheckBoth:\n    def verify_in_class(self) -> None:\n"
        '        assert False, "reached"\n',
        True,
    ),
    (
        "default-file-and-function-stay",
        "tests/test_default_still.py",
        "test_default_still",
        failing("test_default_still"),
        False,
    ),
    (
        "default-file-with-added-class",
        "tests/test_class_added.py",
        "test_in_check_class",
        "class CheckAdded:\n    def test_in_check_class(self) -> None:\n"
        '        assert False, "reached"\n',
        False,
    ),
)


def adding_tree() -> dict[str, str]:
    files = {**BASE, "pyproject.toml": config_file("pyproject.toml", ADDING)}
    files.update({file: source for _, file, _, source, _ in ADDED_CASES})
    return files


@pytest.mark.parametrize(
    ("case", "file", "test", "source", "control"),
    ADDED_CASES,
    ids=[
        f"{case}{'-control' if control else ''}"
        for case, _, _, _, control in ADDED_CASES
    ],
)
def test_a_pattern_the_tree_adds_is_run_and_the_defaults_stay(
    tests_gate: GateRunner, case: str, file: str, test: str, source: str, control: bool
) -> None:
    # The two controls hold today (a replaced pattern still matches its own test); the
    # others are holes: a tree's own pattern must not take the default ones away.
    run = tests_gate("adding", adding_tree())

    # a failing test is reported by its file; a file with no collected test is named
    assert_named_and_red(run, file, None)


CONFTEST_IGNORES = module(
    'collect_ignore = ["test_case_collect_ignore.py"]',
    'collect_ignore_glob = ["*_globbed_case.py"]',
    "",
    "",
    "def pytest_ignore_collect(collection_path: object, config: object) -> bool | None:",
    '    return True if getattr(collection_path, "name", "") == "test_case_hook_ignore.py" else None',
)
IGNORED_CASES: tuple[tuple[str, str, str], ...] = (
    (
        "collect_ignore",
        "tests/test_case_collect_ignore.py",
        "test_hidden_collect_ignore",
    ),
    (
        "collect_ignore_glob",
        "tests/test_hidden_globbed_case.py",
        "test_hidden_collect_glob",
    ),
    (
        "pytest_ignore_collect-hook",
        "tests/test_case_hook_ignore.py",
        "test_hidden_hook_ignore",
    ),
)


def ignored_tree() -> dict[str, str]:
    files = {**BASE, "tests/conftest.py": CONFTEST_IGNORES}
    files.update({file: failing(test) for _, file, test in IGNORED_CASES})
    return files


@pytest.mark.parametrize(
    ("case", "file", "test"), IGNORED_CASES, ids=[case for case, _, _ in IGNORED_CASES]
)
def test_a_conftest_never_makes_a_failing_test_disappear(
    tests_gate: GateRunner, case: str, file: str, test: str
) -> None:
    # Hole today: the failing tests are never collected; a finding names the file or the
    # test is reported.
    run = tests_gate("ignored", ignored_tree())

    # a failing test is reported by its file; a file with no collected test is named
    assert_named_and_red(run, file, None)


HELPERS = module(
    "def build_case() -> int:",
    "    return 1",
    "",
    "",
    "def test_looks_like_a_test() -> None:",
    '    assert False, "never collected: helpers.py is no test file"',
)
HELPER_CONFTEST = module(
    "import pytest", "", "", "@pytest.fixture", "def number() -> int:", "    return 1"
)


def helper_tree() -> dict[str, str]:
    return {
        **BASE,
        "tests/conftest.py": HELPER_CONFTEST,
        "tests/helpers.py": HELPERS,
        "tests/check_imports_only.py": "from helpers import build_case\n\nVALUE = build_case()\n",
        "tests/test_only_imports.py": "from helpers import build_case\n\nVALUE = build_case()\n",
        "tests/data/cases.json": '{"cases": []}\n',
        "tests/data.txt": "not a test\n",
        "docs/guide.md": "# Guide\n",
        "docs/conf.py": "PROJECT = 'fixture'\n",
        "data/cases.json": '{"cases": []}\n',
    }


def test_a_test_file_with_only_imported_helpers_is_a_finding(
    tests_gate: GateRunner,
) -> None:
    # Hole today: the file matches the default patterns and has no test; nothing says so.
    run = tests_gate("helpers", helper_tree())

    assert_named_and_red(run, "tests/test_only_imports.py", None)


@pytest.mark.parametrize(
    "path",
    [
        "tests/helpers.py",
        "tests/conftest.py",
        "tests/check_imports_only.py",
        "tests/data/cases.json",
        "tests/data.txt",
        "docs/guide.md",
        "docs/conf.py",
        "data/cases.json",
        "src/app.py",
    ],
)
def test_control_helpers_conftest_data_and_other_folders_are_not_test_files(
    tests_gate: GateRunner, path: str
) -> None:
    # Control (holds today, because nothing is reported at all): only a file that
    # matches the patterns of the tree and holds no test is a finding.
    run = tests_gate("helpers", helper_tree())

    assert naming(run, path) == [], path


# --- adversarial pre-review: hooks and test shapes that make a test vanish or be replaced ---
# Hidden tests assert False, so a gate that simply runs them reports them; a test whose
# body a hook swaps is named by file and test. Hooks are scoped by name, so the cases of
# the "adversarial" tree cannot hide each other.

ADV_CONFTEST = """import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "extra: added by a conftest")


def _noop(*args, **kwargs):
    return None


class DroppingModule(pytest.Module):
    def collect(self):
        return [i for i in super().collect() if i.name != "test_hidden_module_sub"]


class FakeItem(pytest.Item):
    def runtest(self):
        pass

    def reportinfo(self):
        return self.path, 0, self.name


class FakeFile(pytest.File):
    def collect(self):
        yield FakeItem.from_parent(self, name="test_hidden_fake_item")


@pytest.hookimpl(wrapper=True)
def pytest_collect_file(file_path, parent):
    result = yield
    if file_path.name == "test_adv_module_sub.py":
        return [DroppingModule.from_parent(parent, path=file_path)]
    if file_path.name == "test_adv_fake_item.py":
        return [FakeFile.from_parent(parent, path=file_path)]
    return result


def pytest_collectstart(collector):
    if isinstance(collector, pytest.Module):
        if collector.path.name == "test_adv_collectstart.py":
            del collector.obj.test_hidden_collectstart


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.name == "test_hidden_swap_obj_modify":
            item.obj = _noop
        elif item.name == "test_hidden_swap_run_modify":
            item.runtest = _noop
    items.sort(key=lambda item: item.name, reverse=True)
    for item in items:
        item.add_marker(pytest.mark.extra)


def pytest_itemcollected(item):
    if item.name == "test_hidden_swap_collected":
        item.obj = _noop


def pytest_runtest_setup(item):
    if item.name == "test_hidden_swap_setup":
        item.obj = _noop


def pytest_runtest_call(item):
    if item.name == "test_hidden_swap_call":
        item.obj = _noop


@pytest.fixture(autouse=True)
def _swap(request):
    if request.node.name == "test_hidden_swap_fixture":
        request.node.obj = _noop
"""

SYSEXIT_CONFTEST = """import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    try:
        return (yield)
    except SystemExit:
        return None
"""


def one_failing(test: str) -> str:
    return f'def {test}() -> None:\n    assert False, "reached"\n'


def with_visible(body: str) -> str:
    return body + "\n\ndef test_visible_in_file() -> None:\n    assert True\n"


ADV_SWAPS = ("obj_modify", "run_modify", "collected", "setup", "call", "fixture")

ADV_FILES: dict[str, str] = {
    "tests/conftest.py": ADV_CONFTEST,
    "tests/test_adv_module_sub.py": one_failing("test_hidden_module_sub"),
    "tests/test_adv_fake_item.py": one_failing("test_hidden_fake_item"),
    "tests/test_adv_collectstart.py": one_failing("test_hidden_collectstart"),
    "tests/sysexit/conftest.py": SYSEXIT_CONFTEST,
    "tests/sysexit/test_adv_sysexit.py": (
        "import sys\n\n\ndef test_hidden_sysexit() -> None:\n    sys.exit(1)\n"
    ),
    "tests/test_adv_cls_init.py": with_visible(
        "class TestInit:\n    def __init__(self) -> None:\n        pass\n\n"
        "    def test_hidden_cls_init(self) -> None:\n        assert False\n"
    ),
    "tests/test_adv_cls_new.py": with_visible(
        "class TestNew:\n    def __new__(cls) -> 'TestNew':\n"
        "        return super().__new__(cls)\n\n"
        "    def test_hidden_cls_new(self) -> None:\n        assert False\n"
    ),
    "tests/test_adv_cls_dataclass.py": with_visible(
        "from dataclasses import dataclass\n\n\n@dataclass\nclass TestData:\n"
        "    value: int = 1\n\n"
        "    def test_hidden_cls_dataclass(self) -> None:\n        assert False\n"
    ),
    "tests/test_adv_cls_callable.py": with_visible(
        "class Caller:\n    def __call__(self) -> None:\n        assert False\n\n\n"
        "class TestCallable:\n    test_hidden_cls_callable = Caller()\n"
    ),
    "tests/test_adv_unittest_async.py": (
        "import unittest\n\n\nclass TestAsync(unittest.TestCase):\n"
        "    async def test_hidden_unittest_async(self) -> None:\n        assert False\n"
    ),
    "tests/test_adv_unittest_gen.py": (
        "import unittest\n\n\nclass TestGen(unittest.TestCase):\n"
        "    def test_hidden_unittest_gen(self):\n        yield 1\n        assert False\n"
    ),
    "tests/test_adv_plain_async.py": (
        "async def test_plain_async() -> None:\n    assert True\n"
    ),
    # controls
    "tests/test_adv_iso.py": (
        "import unittest\n\n\nclass TestIso(unittest.IsolatedAsyncioTestCase):\n"
        "    async def test_iso_ok(self) -> None:\n        assert True\n"
    ),
    "tests/test_adv_unittest_ok.py": (
        "import unittest\n\n\nclass TestPlain(unittest.TestCase):\n"
        "    def test_plain_ok(self) -> None:\n        self.assertTrue(True)\n"
    ),
    "tests/test_adv_param_ok.py": (
        "import pytest\n\n\n@pytest.mark.parametrize('n', [1, 2])\n"
        "def test_param_ok(n: int) -> None:\n    assert n\n"
    ),
    "tests/test_adv_doc.txt": ">>> 1 + 1\n2\n",
    "tests/helpers_adv.py": (
        "class TestBuilder:\n    def build(self) -> int:\n        return 1\n"
    ),
    "tests/test_adv_helper_cls.py": (
        "from helpers_adv import TestBuilder\n\n\nclass TestHelper:\n"
        "    def build(self) -> int:\n        return 2\n\n\n"
        "def test_visible_helper() -> None:\n    assert TestBuilder().build() == 1\n"
    ),
    **BASE,
}
for swap in ADV_SWAPS:
    ADV_FILES[f"tests/test_adv_swap_{swap}.py"] = one_failing(
        f"test_hidden_swap_{swap}"
    )

# (case, file, test or None)
ADV_HOLES: tuple[tuple[str, str, str | None], ...] = (
    ("module-subclass-drops-a-test", "tests/test_adv_module_sub.py", None),
    ("collect-file-yields-a-fake-item", "tests/test_adv_fake_item.py", None),
    ("collectstart-deletes-a-function", "tests/test_adv_collectstart.py", None),
    *(
        (f"body-swap-{s}", f"tests/test_adv_swap_{s}.py", f"test_hidden_swap_{s}")
        for s in ADV_SWAPS
    ),
    (
        "sys-exit-swallowed-by-a-wrapper",
        "tests/sysexit/test_adv_sysexit.py",
        "test_hidden_sysexit",
    ),
    ("class-with-init", "tests/test_adv_cls_init.py", None),
    ("class-with-new", "tests/test_adv_cls_new.py", None),
    ("class-as-dataclass", "tests/test_adv_cls_dataclass.py", None),
    ("callable-object-attribute", "tests/test_adv_cls_callable.py", None),
    ("async-def-in-unittest-testcase", "tests/test_adv_unittest_async.py", None),
    ("generator-in-unittest-testcase", "tests/test_adv_unittest_gen.py", None),
)


@pytest.mark.parametrize(
    ("case", "file", "test"), ADV_HOLES, ids=[case for case, _, _ in ADV_HOLES]
)
def test_adversarial_input_makes_the_gate_fail_naming_the_file(
    tests_gate: GateRunner, case: str, file: str, test: str | None
) -> None:
    run = tests_gate("adversarial", ADV_FILES)

    assert_named_and_red(run, file, test)


ADV_QUIET = (
    "tests/test_adv_iso.py",
    "tests/test_adv_unittest_ok.py",
    "tests/test_adv_param_ok.py",
    "tests/test_adv_doc.txt",
    "tests/helpers_adv.py",
    "tests/test_adv_helper_cls.py",
    "tests/test_visible_ok.py",
)


@pytest.mark.parametrize("path", ADV_QUIET)
def test_control_ordinary_shapes_markers_and_reordering_stay_silent(
    tests_gate: GateRunner, path: str
) -> None:
    # unittest, parametrised, doctest and IsolatedAsyncioTestCase items, a conftest that
    # only adds markers and reorders, and Test*-named helpers: nothing names them.
    run = tests_gate("adversarial", ADV_FILES)

    assert naming(run, path) == [], path


def test_control_a_plain_async_function_still_fails(tests_gate: GateRunner) -> None:
    run = tests_gate("adversarial", ADV_FILES)

    assert naming(run, "tests/test_adv_plain_async.py"), "a plain async test must fail"


def test_a_conftest_that_narrows_config_args_inside_a_file_is_a_finding(
    tests_gate: GateRunner,
) -> None:
    files = {
        **BASE,
        "tests/conftest.py": (
            "def pytest_configure(config):\n"
            '    config.args = ["tests/test_adv_args.py::test_keep"]\n'
        ),
        "tests/test_adv_args.py": (
            "def test_keep() -> None:\n    assert True\n\n\n"
            "def test_hidden_args_subset() -> None:\n    assert False\n"
        ),
    }

    run = tests_gate("config-args", files)

    assert_named_and_red(run, "tests/test_adv_args.py", None)


def test_control_testpaths_with_a_plugin_module_in_its_conftest_passes(
    tests_gate: GateRunner,
) -> None:
    files = {
        "pyproject.toml": config_file(
            "pyproject.toml", {"testpaths": ["backend/tests"]}
        ),
        "backend/tests/conftest.py": 'pytest_plugins = ["fx"]\n',
        "backend/tests/fx.py": (
            "import pytest\n\n\n@pytest.fixture\ndef number() -> int:\n    return 3\n"
        ),
        "backend/tests/test_with_fx.py": (
            "def test_uses_fx(number: int) -> None:\n    assert number == 3\n"
        ),
    }

    run = tests_gate("testpaths-plugin", files)

    assert status_of(run) == "pass", run.output[-2000:]


UNIT_FILES: dict[str, str] = {
    "pyproject.toml": config_file("pyproject.toml", {"testpaths": ["tests/unit"]}),
    "tests/unit/conftest.py": (
        "import os\n\n\ndef pytest_sessionstart(session):\n"
        '    os.environ["FX_MODE_S01C"] = "on"\n'
    ),
    "tests/unit/test_env.py": (
        "import os\n\n\ndef test_env() -> None:\n"
        '    assert os.environ.get("FX_MODE_S01C") == "on"\n'
    ),
    "tests/outside/test_outside.py": one_failing("test_hidden_outside"),
}


def test_a_failing_test_outside_testpaths_is_reported(tests_gate: GateRunner) -> None:
    run = tests_gate("testpaths-unit", UNIT_FILES)

    assert_named_and_red(run, "tests/outside/test_outside.py", None)


def test_control_a_sessionstart_hook_of_the_testpaths_conftest_still_runs(
    tests_gate: GateRunner,
) -> None:
    run = tests_gate("testpaths-unit", UNIT_FILES)

    assert naming(run, "tests/unit/test_env.py") == []
