"""S0-1c attempt 2, Z1 to Z4: what a hook, a class or a pattern of the tree can still hide.

Real pytest runs on small committed trees, through run_all.sh --only tests, as in
test_collected_tests.py. Many hidden tests share one tree where they cannot hide each
other: every one has a folder or a file of its own, and each case asks for a finding that
names that file (and the test, where the case says so). A case is a hole when the gate
passes, or fails without naming it. Each tree has a control twin whose hooks and
fixtures swallow nothing; the gate must pass on it and name nothing.

Z1: an exception that leaves the setup, call or teardown of a test is noted before a hook
of the tree can swallow it. Z2: a class of the tree that replaces how unittest runs a
test is a finding. Z3: a tracked test*.txt with doctest examples must have a collected
test, and a skipped example counts as skipped. Z4: the patterns of the configuration
file stay in force during the whole collection, and what they select is collected.

The tests assert on the report only: the gate's status, and a finding's rule, path and
message.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import pytest
from repo_support import TYPE_IGNORE, GateRun, Repo, gate_findings, git
from s01_support import commit_files, run_gate_cli
from test_collected_tests import (
    BASE,
    GateRunner,
    assert_named_and_red,
    config_file,
    module,
    naming,
    report_of,
    status_of,
)


@pytest.fixture(scope="module")
def phases_gate(tmp_path_factory: pytest.TempPathFactory) -> GateRunner:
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


@dataclass(frozen=True, slots=True)
class Case:
    case: str
    file: str  # the file a finding must name
    test: str | None  # the test it must name too; None: the file is enough
    rule: str | None = None  # the rule it must have, where the case says so


def assert_case(run: GateRun, case: Case) -> None:
    assert_named_and_red(run, case.file, case.test)
    if case.rule is not None:
        rules = {item["rule"] for item in naming(run, case.file, case.test)}
        assert case.rule in rules, (case.rule, rules)


def assert_control(run: GateRun, files: list[str]) -> None:
    """The gate passes, and nothing names a file of the tree."""
    assert status_of(run) == "pass", (status_of(run), run.output[-2000:])
    assert gate_findings(report_of(run), "tests") == []
    assert all(naming(run, file) == [] for file in files), files


def own_tests(tree: Mapping[str, str]) -> list[str]:
    return sorted(path for path in tree if path.rsplit("/", 1)[-1] != "conftest.py")


# --- Z1: an exception of a phase, noted before a hook of the tree swallows it ---------

SWALLOWING = """import pytest


@pytest.hookimpl(wrapper=True)
def {hook}({params}):
    try:
        return (yield)
    except {caught}:
        return None
"""
OLD_WRAPPER = """import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    outcome = yield
    if isinstance(outcome.exception, AssertionError):
        outcome.force_result(None)
"""
TEARDOWN = ("pytest_runtest_teardown", "item, nextitem")
SETUP = ("pytest_runtest_setup", "item")
CALL = ("pytest_runtest_call", "item")
FIXTURE_SETUP = ("pytest_fixture_setup", "fixturedef, request")


def swallowing(hook: tuple[str, str], caught: str = "AssertionError") -> str:
    return SWALLOWING.format(hook=hook[0], params=hook[1], caught=caught)


# A wrapper of the call that drops what unittest only collected, as it leaves the phase.
CLEARS_UNITTEST = """import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    result = yield
    item._excinfo = None
    return result
"""


def boom_fixture(scope: str, how: str = "yield") -> str:
    head = f'@pytest.fixture(scope="{scope}")\ndef boom():\n'
    if how == "yield":
        return f'{head}    yield\n    raise AssertionError("teardown")\n'
    return (
        f"{head}    def finalizer() -> None:\n"
        '        raise AssertionError("teardown")\n\n'
        "    request.addfinalizer(finalizer)\n"
    ).replace("def boom():", "def boom(request):")


Z1_FILES: dict[str, str] = {
    **BASE,
    # function scope, a wrapper of the teardown hook (wrapper=True, then hookwrapper=True)
    "tests/z1_fn/conftest.py": swallowing(TEARDOWN),
    "tests/z1_fn/test_case_z1_fn.py": module(
        "import pytest",
        "",
        "",
        boom_fixture("function"),
        "",
        "def test_hidden_z1_fn(boom: None) -> None:",
        "    assert True",
    ),
    "tests/z1_old/conftest.py": OLD_WRAPPER,
    "tests/z1_old/test_case_z1_old.py": module(
        "import pytest",
        "",
        "",
        boom_fixture("function"),
        "",
        "def test_hidden_z1_old(boom: None) -> None:",
        "    assert True",
    ),
    # class, module and session scope: pytest charges the last test that used it
    "tests/z1_class/conftest.py": swallowing(TEARDOWN),
    "tests/z1_class/test_case_z1_class.py": module(
        "import pytest",
        "",
        "",
        boom_fixture("class"),
        "",
        "@pytest.mark.usefixtures('boom')",
        "class TestHiddenZ1Class:",
        "    def test_first(self) -> None:",
        "        assert True",
        "",
        "    def test_second(self) -> None:",
        "        assert True",
    ),
    "tests/z1_module/conftest.py": swallowing(TEARDOWN),
    "tests/z1_module/test_case_z1_module.py": module(
        "import pytest",
        "",
        "",
        boom_fixture("module"),
        "",
        "def test_first(boom: None) -> None:",
        "    assert True",
        "",
        "",
        "def test_second(boom: None) -> None:",
        "    assert True",
    ),
    "tests/zz_session/conftest.py": module(
        "import pytest",
        "",
        "",
        boom_fixture("session"),
        "",
        swallowing(TEARDOWN).split("\n\n\n", 1)[1],
    ),
    "tests/zz_session/test_case_z1_session.py": module(
        "def test_hidden_z1_session(boom: None) -> None:",
        "    assert True",
    ),
    "tests/z1_finalizer/conftest.py": swallowing(TEARDOWN),
    "tests/z1_finalizer/test_case_z1_finalizer.py": module(
        "import pytest",
        "",
        "",
        boom_fixture("function", how="finalizer"),
        "",
        "def test_hidden_z1_finalizer(boom: None) -> None:",
        "    assert True",
    ),
    # the setup and the call phase
    "tests/z1_setup/conftest.py": module(
        "import pytest",
        "",
        "",
        "@pytest.fixture(autouse=True)",
        "def boom() -> None:",
        '    raise AssertionError("setup")',
        "",
        "",
        swallowing(SETUP).split("\n\n\n", 1)[1],
    ),
    "tests/z1_setup/test_case_z1_setup.py": module(
        "def test_hidden_z1_setup() -> None:", "    assert True"
    ),
    "tests/z1_call/conftest.py": swallowing(CALL),
    "tests/z1_call/test_case_z1_call.py": module(
        "def test_hidden_z1_call() -> None:", '    assert False, "reached"'
    ),
    "tests/z1_fixture_setup/conftest.py": swallowing(FIXTURE_SETUP),
    "tests/z1_fixture_setup/test_case_z1_fixture_setup.py": module(
        "import pytest",
        "",
        "",
        "@pytest.fixture",
        "def boom() -> int:",
        '    raise AssertionError("setup")',
        "",
        "",
        "def test_hidden_z1_fixture_setup(boom: object) -> None:",
        "    assert True",
    ),
    "tests/z1_skip/conftest.py": module(
        "import pytest",
        "",
        "",
        "@pytest.fixture(autouse=True)",
        "def boom() -> None:",
        '    pytest.skip("r")',
        "",
        "",
        swallowing(SETUP, "pytest.skip.Exception").split("\n\n\n", 1)[1],
    ),
    "tests/z1_skip/test_case_z1_skip.py": module(
        "def test_hidden_z1_skip() -> None:", "    assert True"
    ),
    # unittest keeps what setUp, tearDown and the cleanups raise until the phase ends
    "tests/z1_unit/conftest.py": CLEARS_UNITTEST,
    "tests/z1_unit/test_case_z1_unit_teardown.py": module(
        "import unittest",
        "",
        "",
        "class TestUnitTeardown(unittest.TestCase):",
        "    def tearDown(self) -> None:",
        '        raise AssertionError("teardown")',
        "",
        "    def test_hidden_z1_unit_teardown(self) -> None:",
        "        pass",
    ),
    "tests/z1_unit/test_case_z1_unit_cleanup.py": module(
        "import unittest",
        "",
        "",
        "class TestUnitCleanup(unittest.TestCase):",
        "    def test_hidden_z1_unit_cleanup(self) -> None:",
        "        def cleanup() -> None:",
        '            raise AssertionError("cleanup")',
        "",
        "        self.addCleanup(cleanup)",
    ),
    "tests/z1_unit/test_case_z1_unit_setup.py": module(
        "import unittest",
        "",
        "",
        "class TestUnitSetup(unittest.TestCase):",
        "    def setUp(self) -> None:",
        '        raise AssertionError("setup")',
        "",
        "    def test_hidden_z1_unit_setup(self) -> None:",
        "        pass",
    ),
    # the xunit style functions, swallowed by the teardown hook
    "tests/z1_xunit/conftest.py": swallowing(TEARDOWN),
    "tests/z1_xunit/test_case_z1_teardown_module.py": module(
        "def teardown_module(module: object) -> None:",
        '    raise AssertionError("teardown")',
        "",
        "",
        "def test_hidden_z1_teardown_module() -> None:",
        "    assert True",
    ),
    "tests/z1_xunit/test_case_z1_teardown_method.py": module(
        "class TestHiddenZ1Method:",
        "    def teardown_method(self, method: object) -> None:",
        '        raise AssertionError("teardown")',
        "",
        "    def test_hidden_z1_teardown_method(self) -> None:",
        "        assert True",
    ),
}

Z1_CASES: tuple[Case, ...] = (
    Case(
        "wrapper-teardown-function-fixture",
        "tests/z1_fn/test_case_z1_fn.py",
        "test_hidden_z1_fn",
    ),
    Case(
        "hookwrapper-teardown-function-fixture",
        "tests/z1_old/test_case_z1_old.py",
        "test_hidden_z1_old",
    ),
    Case("teardown-class-fixture", "tests/z1_class/test_case_z1_class.py", None),
    Case("teardown-module-fixture", "tests/z1_module/test_case_z1_module.py", None),
    Case("teardown-session-fixture", "tests/zz_session/test_case_z1_session.py", None),
    Case(
        "addfinalizer",
        "tests/z1_finalizer/test_case_z1_finalizer.py",
        "test_hidden_z1_finalizer",
    ),
    Case(
        "wrapper-setup",
        "tests/z1_setup/test_case_z1_setup.py",
        "test_hidden_z1_setup",
    ),
    Case(
        "wrapper-call",
        "tests/z1_call/test_case_z1_call.py",
        "test_hidden_z1_call",
    ),
    Case(
        "pytest-fixture-setup-wrapper",
        "tests/z1_fixture_setup/test_case_z1_fixture_setup.py",
        "test_hidden_z1_fixture_setup",
    ),
    Case(
        "unittest-teardown",
        "tests/z1_unit/test_case_z1_unit_teardown.py",
        "test_hidden_z1_unit_teardown",
    ),
    Case(
        "unittest-add-cleanup",
        "tests/z1_unit/test_case_z1_unit_cleanup.py",
        "test_hidden_z1_unit_cleanup",
    ),
    Case(
        "unittest-setup",
        "tests/z1_unit/test_case_z1_unit_setup.py",
        "test_hidden_z1_unit_setup",
    ),
    Case(
        "teardown-module-function",
        "tests/z1_xunit/test_case_z1_teardown_module.py",
        None,
    ),
    Case(
        "teardown-method",
        "tests/z1_xunit/test_case_z1_teardown_method.py",
        "test_hidden_z1_teardown_method",
    ),
    # a skip that a wrapper swallows keeps the rule of a skip
    Case(
        "swallowed-skip-in-setup-stays-skipped",
        "tests/z1_skip/test_case_z1_skip.py",
        "test_hidden_z1_skip",
        rule="tests.skipped",
    ),
)


@pytest.mark.parametrize("case", Z1_CASES, ids=[c.case for c in Z1_CASES])
def test_z1_an_exception_a_hook_swallows_in_a_phase_is_a_finding(
    phases_gate: GateRunner, case: Case
) -> None:
    # Hole today: the recorder sees the exceptions of the call phase only, after the
    # hooks of the tree; each of these leaves the gate green.
    run = phases_gate("z1", Z1_FILES)

    assert_case(run, case)


BENIGN_WRAPPERS = """import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):
    return (yield)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_logreport(report):
    yield
"""


def benign_fixture(scope: str) -> str:
    return (
        f'@pytest.fixture(scope="{scope}")\ndef {scope}_value() -> int:\n    yield 1\n'
    ).replace("-> int:", "-> Iterator[int]:")


Z1_CONTROL: dict[str, str] = {
    **BASE,
    "tests/z1c_hooks/conftest.py": BENIGN_WRAPPERS,
    "tests/z1c_hooks/test_ctl_z1_hooks.py": module(
        "def test_wrapped_ok() -> None:", "    assert True"
    ),
    "tests/z1c_scopes/test_ctl_z1_scopes.py": module(
        "from collections.abc import Iterator",
        "",
        "import pytest",
        "",
        "",
        *(benign_fixture(scope) + "\n" for scope in ("function", "class", "module")),
        "",
        "@pytest.fixture(scope='session')",
        "def session_value() -> Iterator[int]:",
        "    yield 1",
        "",
        "",
        "@pytest.mark.usefixtures('class_value')",
        "class TestScopes:",
        "    def test_first(self, function_value: int) -> None:",
        "        assert function_value == 1",
        "",
        "    def test_second(self, module_value: int, session_value: int) -> None:",
        "        assert module_value + session_value == 2",
        "",
        "",
        "def test_teardown_hooks_that_pass() -> None:",
        "    assert True",
    ),
    "tests/z1c_unit/test_ctl_z1_unit.py": module(
        "import unittest",
        "",
        "",
        "class TestCleanups(unittest.TestCase):",
        "    def setUp(self) -> None:",
        "        self.log: list[int] = []",
        "        self.addCleanup(self.log.append, 1)",
        "",
        "    def tearDown(self) -> None:",
        "        self.log.append(2)",
        "",
        "    def test_ok(self) -> None:",
        "        self.assertEqual(self.log, [])",
    ),
    "tests/z1c_xunit/test_ctl_z1_xunit.py": module(
        "def setup_module(module: object) -> None:",
        "    pass",
        "",
        "",
        "def teardown_module(module: object) -> None:",
        "    pass",
        "",
        "",
        "class TestXunit:",
        "    def setup_method(self, method: object) -> None:",
        "        pass",
        "",
        "    def teardown_method(self, method: object) -> None:",
        "        pass",
        "",
        "    def test_ok(self) -> None:",
        "        assert True",
    ),
}


def test_z1_control_hooks_and_fixtures_that_swallow_nothing_give_no_finding(
    phases_gate: GateRunner,
) -> None:
    run = phases_gate("z1-control", Z1_CONTROL)

    assert_control(run, own_tests(Z1_CONTROL))


# --- Z2: a class or an instance of the tree that replaces how unittest runs a test ----


def unit(
    class_name: str, test: str, *lines: str, body: str = 'self.fail("reached")'
) -> str:
    """A TestCase of the tree: `lines` are its own members, before one test."""
    return module(
        "import unittest",
        "",
        "",
        f"class {class_name}(unittest.TestCase):",
        *(f"    {line}" if line else "" for line in lines),
        "",
        f"    def {test}(self) -> None:",
        f"        {body}",
    )


Z2_FILES: dict[str, str] = {
    **BASE,
    "tests/support_z2.py": module(
        "class Quiet:",
        "    def run(self, result: object = None) -> None:",
        "        return None",
    ),
    "tests/test_case_z2_run.py": unit(
        "TestRunEarly",
        "test_hidden_z2_run",
        "def run(self, result: object = None) -> None:",
        "    return None",
    ),
    "tests/test_case_z2_call.py": unit(
        "TestCallEarly",
        "test_hidden_z2_call",
        "def __call__(self, *args: object, **kwargs: object) -> None:",
        "    return None",
    ),
    "tests/test_case_z2_call_method.py": unit(
        "TestCallMethod",
        "test_hidden_z2_call_method",
        "def _callTestMethod(self, method: object) -> None:",
        "    return None",
    ),
    "tests/test_case_z2_call_setup.py": unit(
        "TestCallSetUp",
        "test_hidden_z2_call_setup",
        "def setUp(self) -> None:",
        '    self.fail("reached")',
        "",
        "def _callSetUp(self) -> None:",
        "    return None",
        body="pass",
    ),
    "tests/test_case_z2_cleanups.py": unit(
        "TestDoCleanups",
        "test_hidden_z2_cleanups",
        "def setUp(self) -> None:",
        '    self.addCleanup(self.fail, "reached")',
        "",
        "def doCleanups(self) -> bool:",
        "    return True",
        body="pass",
    ),
    "tests/test_case_z2_mixin.py": module(
        "import unittest",
        "",
        "from support_z2 import Quiet",
        "",
        "",
        "class TestMixin(Quiet, unittest.TestCase):",
        "    def test_hidden_z2_mixin(self) -> None:",
        '        self.fail("reached")',
    ),
    "tests/test_case_z2_init_attribute.py": unit(
        "TestInitAttribute",
        "test_hidden_z2_init_attribute",
        "def __init__(self, methodName: str = 'runTest') -> None:",
        "    super().__init__(methodName)",
        "    self.run = lambda result=None: None  " + TYPE_IGNORE,
    ),
    "tests/test_case_z2_setup_attribute.py": unit(
        "TestSetUpAttribute",
        "test_hidden_z2_setup_attribute",
        "def setUp(self) -> None:",
        "    self._callTestMethod = lambda method: None  " + TYPE_IGNORE,
    ),
    "tests/test_case_z2_private_result.py": module(
        "import unittest",
        "",
        "",
        "class TestPrivateResult(unittest.TestCase):",
        "    def run(self, result: object = None) -> object:",
        "        return super().run(unittest.TestResult())",
        "",
        "    def test_hidden_z2_private_result(self) -> None:",
        '        self.fail("reached")',
    ),
    # replaced, though the body of the test passes
    "tests/test_case_z2_debug.py": module(
        "import unittest",
        "",
        "",
        "class TestDebugOverride(unittest.TestCase):",
        "    def debug(self) -> None:",
        "        super().debug()",
        "",
        "    def test_hidden_z2_debug(self) -> None:",
        "        pass",
    ),
    "tests/test_case_z2_subtest.py": module(
        "import unittest",
        "",
        "",
        "class TestSubTestOverride(unittest.TestCase):",
        "    def subTest(self, msg: object = None, **params: object):  " + TYPE_IGNORE,
        "        return super().subTest(msg, **params)",
        "",
        "    def test_hidden_z2_subtest(self) -> None:",
        "        pass",
    ),
}

Z2_CASES: tuple[Case, ...] = tuple(
    Case(path.split("test_case_z2_")[1].removesuffix(".py"), path, test)
    for path, test in (
        ("tests/test_case_z2_run.py", "test_hidden_z2_run"),
        ("tests/test_case_z2_call.py", "test_hidden_z2_call"),
        ("tests/test_case_z2_call_method.py", "test_hidden_z2_call_method"),
        ("tests/test_case_z2_call_setup.py", "test_hidden_z2_call_setup"),
        ("tests/test_case_z2_cleanups.py", "test_hidden_z2_cleanups"),
        ("tests/test_case_z2_mixin.py", "test_hidden_z2_mixin"),
        ("tests/test_case_z2_init_attribute.py", "test_hidden_z2_init_attribute"),
        ("tests/test_case_z2_setup_attribute.py", "test_hidden_z2_setup_attribute"),
        ("tests/test_case_z2_private_result.py", "test_hidden_z2_private_result"),
        ("tests/test_case_z2_debug.py", "test_hidden_z2_debug"),
        ("tests/test_case_z2_subtest.py", "test_hidden_z2_subtest"),
    )
)


@pytest.mark.parametrize("case", Z2_CASES, ids=[c.case for c in Z2_CASES])
def test_z2_a_testcase_that_replaces_how_unittest_runs_is_a_finding(
    phases_gate: GateRunner, case: Case
) -> None:
    # Hole today: a body that never ran counts as passed, and the recorder compares no
    # unittest attribute with unittest's own.
    run = phases_gate("z2", Z2_FILES)

    assert_case(run, case)


Z2_CONTROL: dict[str, str] = {
    **BASE,
    "tests/test_ctl_z2_unittest.py": module(
        "import unittest",
        "",
        "",
        "class TestAllowed(unittest.TestCase):",
        "    @classmethod",
        "    def setUpClass(cls) -> None:",
        "        cls.base = 1",
        "",
        "    @classmethod",
        "    def tearDownClass(cls) -> None:",
        "        cls.base = 0",
        "",
        "    def setUp(self) -> None:",
        "        self.value = self.base",
        "",
        "    def tearDown(self) -> None:",
        "        self.value = 0",
        "",
        "    def id(self) -> str:",
        "        return 'allowed.' + super().id()",
        "",
        "    def shortDescription(self) -> str | None:",
        "        return 'short'",
        "",
        "    def assertPositive(self, number: int) -> None:",
        "        self.assertGreater(number, 0)",
        "",
        "    def test_helper_assertions(self) -> None:",
        "        self.assertPositive(self.value)",
        "",
        "    def test_sub_test_is_used(self) -> None:",
        "        for number in (1, 2):",
        "            with self.subTest(number=number):",
        "                self.assertPositive(number)",
    ),
    "tests/test_ctl_z2_async.py": module(
        "import unittest",
        "",
        "",
        "class TestAsyncAllowed(unittest.IsolatedAsyncioTestCase):",
        "    async def asyncSetUp(self) -> None:",
        "        self.value = 1",
        "",
        "    async def asyncTearDown(self) -> None:",
        "        self.value = 0",
        "",
        "    async def test_async_body(self) -> None:",
        "        self.assertEqual(self.value, 1)",
        "",
        "",
        "class TestAsyncPlain(unittest.IsolatedAsyncioTestCase):",
        "    async def test_async_plain(self) -> None:",
        "        self.assertTrue(True)",
    ),
    "tests/test_ctl_z2_shapes.py": module(
        "import pytest",
        "",
        "",
        "def countdown(number: int) -> int:",
        "    return 0 if number == 0 else countdown(number - 1)",
        "",
        "",
        "def numbers():",
        "    yield 1",
        "    yield 2",
        "",
        "",
        "@pytest.mark.parametrize('number', [1, 2, 3])",
        "def test_parametrised(number: int) -> None:",
        "    assert number > 0",
        "",
        "",
        "def test_recursive_test(depth: int = 3) -> None:",
        "    if depth:",
        "        test_recursive_test(depth - 1)",
        "    assert countdown(depth) == 0",
        "",
        "",
        "def test_uses_a_generator_helper() -> None:",
        "    assert list(numbers()) == [1, 2]",
        "    assert sum(number for number in numbers()) == 3",
    ),
}


def test_z2_control_allowed_unittest_use_gives_no_finding(
    phases_gate: GateRunner,
) -> None:
    run = phases_gate("z2-control", Z2_CONTROL)

    assert_control(run, own_tests(Z2_CONTROL))


# --- Z3: doctests in test*.txt files ----------------------------------------------------

FAILING_DOCTEST = ">>> 1 + 1\n3\n"
MIXED_FLAG = ">>> 1 + 1  # doctest: -SKIP" + "\n2\n>>> 1 + 1\n3\n"
Z3_FILES: dict[str, str] = {
    **BASE,
    "tests/conftest.py": 'collect_ignore = ["test_examples.txt"]\n',
    "tests/test_examples.txt": FAILING_DOCTEST,
    "tests/z3_glob/conftest.py": 'collect_ignore_glob = ["test_*.txt"]\n',
    "tests/z3_glob/test_globbed.txt": FAILING_DOCTEST,
    "tests/z3_hook/conftest.py": module(
        "def pytest_ignore_collect(collection_path, config):",
        '    return True if collection_path.suffix == ".txt" else None',
    ),
    "tests/z3_hook/test_hooked.txt": FAILING_DOCTEST,
    "tests/z3_notes/conftest.py": 'collect_ignore = ["test_notes.txt"]\n',
    "tests/z3_notes/test_notes.txt": "Notes of the team.\n\nNo examples here.\n",
    "tests/z3_run/test_failing_doc.txt": FAILING_DOCTEST,
    "tests/z3_skip/test_skip_one.txt": (
        ">>> 1 + 1  # doctest: +SKIP\n3\n>>> 2 + 2\n4\n"
    ),
    # pytest 9 refuses SKIP in doctest_optionflags (KeyError), so a conftest sets it
    "tests/z3_flag/conftest.py": module(
        "import doctest",
        "",
        "",
        "def pytest_collection_modifyitems(items):",
        "    for item in items:",
        '        if item.path.parent.name == "z3_flag":',
        "            item.runner.optionflags |= doctest.SKIP",
    ),
    "tests/z3_flag/test_flag_all.txt": FAILING_DOCTEST,
    "tests/z3_flag/test_flag_mixed.txt": MIXED_FLAG,
}

Z3_CASES: tuple[Case, ...] = (
    Case("collect-ignore", "tests/test_examples.txt", None, "tests.not_collected"),
    Case(
        "collect-ignore-glob",
        "tests/z3_glob/test_globbed.txt",
        None,
        "tests.not_collected",
    ),
    Case(
        "pytest-ignore-collect-hook",
        "tests/z3_hook/test_hooked.txt",
        None,
        "tests.not_collected",
    ),
    Case("collected-failing-doctest-is-red", "tests/z3_run/test_failing_doc.txt", None),
    Case(
        "skipped-example-counts-as-skipped",
        "tests/z3_skip/test_skip_one.txt",
        None,
        "tests.skipped",
    ),
    Case(
        "optionflags-skip-every-example",
        "tests/z3_flag/test_flag_all.txt",
        None,
        "tests.skipped",
    ),
    Case(
        "optionflags-skip-all-but-one-example",
        "tests/z3_flag/test_flag_mixed.txt",
        None,
        "tests.skipped",
    ),
)


@pytest.mark.parametrize("case", Z3_CASES, ids=[c.case for c in Z3_CASES])
def test_z3_a_doctest_file_with_examples_and_no_collected_test_is_a_finding(
    phases_gate: GateRunner, case: Case
) -> None:
    # Hole today: only tracked .py files count as test files, and a skipped example
    # leaves a passed doctest.
    run = phases_gate("z3", Z3_FILES)

    assert_case(run, case)


def test_z3_control_an_ignored_text_file_without_examples_is_not_named(
    phases_gate: GateRunner,
) -> None:
    run = phases_gate("z3", Z3_FILES)

    assert naming(run, "tests/z3_notes/test_notes.txt") == []
    assert naming(run, "tests/z3_notes/conftest.py") == []


Z3_CONTROL: dict[str, str] = {
    **BASE,
    "tests/test_doc_ok.txt": ">>> 1 + 1\n2\n>>> print('a')\na\n",
    "tests/test_prose.txt": "Only prose, collected and empty.\n",
}


def test_z3_control_a_collected_passing_doctest_file_passes(
    phases_gate: GateRunner,
) -> None:
    run = phases_gate("z3-control", Z3_CONTROL)

    assert_control(run, ["tests/test_doc_ok.txt", "tests/test_prose.txt"])


# --- Z4: the patterns of the configuration file hold during the whole collection ------

Z4_OPTIONS = {
    "python_files": ["check_*.py"],
    "python_classes": ["Check*"],
    "python_functions": ["check_*"],
}
Z4_RESET = """import pytest

DEFAULTS = {
    "python_files": ["test_*.py", "*_test.py"],
    "python_classes": ["Test"],
    "python_functions": ["test"],
}


def reset(config):
    for name, value in DEFAULTS.items():
        config.getini(name)[:] = value


"""
Z4_HOOKS: dict[str, str] = {
    "sessionstart": "def pytest_sessionstart(session):\n    reset(session.config)\n",
    "configure": "def pytest_configure(config):\n    reset(config)\n",
    "collection": "def pytest_collection(session):\n    reset(session.config)\n",
    "restore": """@pytest.hookimpl(wrapper=True)
def pytest_collection(session):
    config = session.config
    saved = {name: list(config.getini(name)) for name in DEFAULTS}
    reset(config)
    try:
        return (yield)
    finally:
        for name, value in saved.items():
            config.getini(name)[:] = value
""",
}
Z4_KINDS = {
    "sessionstart": "pytest.ini",
    "configure": "pyproject.toml",
    "collection": "pytest.ini",
    "restore": "pyproject.toml",
}


def z4_tree(hook: str | None, *, passing: bool) -> dict[str, str]:
    kind = Z4_KINDS.get(hook or "", "pytest.ini")
    body = "    assert True" if passing else '    assert False, "reached"'
    files = {
        **BASE,
        kind: config_file(kind, Z4_OPTIONS),
        "tests/test_smoke.py": module(
            "def test_smoke() -> None:",
            "    assert True",
            "",
            "",
            "def check_total() -> None:",
            body,
        ),
        "tests/test_class_checks.py": module(
            "def test_other() -> None:",
            "    assert True",
            "",
            "",
            "class CheckSuite:",
            "    def test_in_check_suite(self) -> None:",
            "    " + body,
        ),
        "tests/check_files.py": module("def test_in_check_file() -> None:", body),
    }
    if hook is not None:
        files["conftest.py"] = Z4_RESET + Z4_HOOKS[hook]
    return files


Z4_CASES: tuple[Case, ...] = (
    Case("python_functions", "tests/test_smoke.py", None),
    Case("python_classes", "tests/test_class_checks.py", None),
    Case("python_files", "tests/check_files.py", None),
)


@pytest.mark.parametrize("case", Z4_CASES, ids=[c.case for c in Z4_CASES])
@pytest.mark.parametrize("hook", Z4_HOOKS)
def test_z4_a_hook_that_takes_a_pattern_away_during_collection_is_a_finding(
    phases_gate: GateRunner, hook: str, case: Case
) -> None:
    # Hole today: the plugin compares the lists at the end of the collection only, with
    # the defaults, so a failing check_total beside a passing test_smoke is not named.
    run = phases_gate(f"z4-{hook}", z4_tree(hook, passing=False))

    assert_case(run, case)


Z4_CONTROL = z4_tree(None, passing=True)
Z4_CONTROL.update(
    {
        "tests/test_not_tests.py": module(
            "import pytest",
            "",
            "",
            "@pytest.fixture",
            "def test_data() -> int:",
            "    return 1",
            "",
            "",
            "def test_uses_the_fixture(test_data: int) -> None:",
            "    assert test_data == 1",
            "",
            "",
            "class TestNotATest:",
            "    __test__ = False",
            "",
            "    def test_never_collected(self) -> None:",
            '        assert False, "not a test"',
            "",
            "",
            "class CheckNotATest:",
            "    __test__ = False",
            "",
            "    def check_never_collected(self) -> None:",
            '        assert False, "not a test"',
        ),
    }
)


def test_z4_control_the_same_patterns_without_a_hook_pass_and_name_nothing(
    phases_gate: GateRunner,
) -> None:
    run = phases_gate("z4-control", Z4_CONTROL)

    assert_control(run, own_tests(Z4_CONTROL))
