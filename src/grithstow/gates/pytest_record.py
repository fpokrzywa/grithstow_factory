"""The tests gate's own pytest plugin: which tests were collected, how each one ended.

Never imported from here. The gate copies this file into a folder of its own under a
random name (grithstow.gates.collected) and loads it with -p, so before any code of the
tree. It puts the default patterns back (the tree's own can only add), notes every test
before a hook of the tree can drop it, and every outcome, and writes one JSON record when
the interpreter ends, after every hook and exit handler of the tree. A test passes by
evidence only: each of its phases was reached and, as seen inside every hook of the tree,
ended without an exception, and its own code started and returned (sys.monitoring).

The record file exists beforehand and holds a mark that only this module then keeps. A
file that is gone or was written to meanwhile is left alone: without the mark it is no
record, and the gate says ERROR. The tests run in this same process, so code of the tree
that sets out to take this module apart can do so; nothing here prevents that.
"""

from __future__ import annotations

import atexit
import fnmatch
import functools
import glob
import inspect
import json
import operator
import os
import sys
import unittest
from collections.abc import Callable, Generator
from contextlib import contextmanager
from doctest import Example
from pathlib import Path
from types import CodeType
from typing import cast

import pytest
from _pytest import fixtures, runner
from _pytest.compat import safe_getattr, safe_isclass
from _pytest.doctest import DoctestItem
from _pytest.nodes import Node
from _pytest.skipping import xfailed_key
from _pytest.unittest import TestCaseFunction, UnitTestCase

_FILE = Path(__file__).with_suffix(".json")
_MARK = _FILE.read_text(encoding="utf-8")
_PROCESS = os.getpid()
# What chooses the tests; the tree's own value of the first three is added to these.
_PATTERNS = {
    "python_files": ("test_*.py", "*_test.py"),
    "python_classes": ("Test",),
    "python_functions": ("test",),
}
_OPTIONS = (*_PATTERNS, "norecursedirs")
# Code of the tree here decides unseen which tests a file has, or whether a body runs.
_DECIDING = (
    "pytest_collectstart",
    "pytest_make_collect_report",
    "pytest_collectreport",
    "pytest_pycollect_makemodule",
    "pytest_pycollect_makeitem",
    "pytest_pyfunc_call",
)
# How unittest runs a test; the last two are its data, which only an instance may have.
_MACHINERY = frozenset(
    {
        *("run", "__call__", "debug", "subTest", "doCleanups", "doClassCleanups"),
        *("addCleanup", "addClassCleanup", "addAsyncCleanup", "enterContext"),
        *("enterClassContext", "enterAsyncContext", "_callSetUp", "_callTestMethod"),
        *("_callTearDown", "_callCleanup", "_callAsync", "_callMaybeAsync"),
        *("_addExpectedFailure", "_addUnexpectedSuccess", "_setupAsyncioRunner"),
        *("_tearDownAsyncioRunner", "__getattribute__", "__setattr__", "__delattr__"),
        *("_outcome", "_cleanups"),
    }
)
# What unittest tells the item, its result: how the test ends, or by the exception.
_RESULTS = {
    "addError": "",
    "addFailure": "",
    "addSkip": "skipped",
    "addExpectedFailure": "xfailed",
    "addUnexpectedSuccess": "xpassed",
    "addSubTest": "",
    "addSuccess": "",
}
# What a node has from its class and never of its own.
_OVERRIDES = frozenset({"runtest", "setup", "teardown", *_RESULTS})
# The hooks of pytest's own that do a phase.
_PHASES: dict[str, object] = {
    "setup": runner.pytest_runtest_setup,
    "call": runner.pytest_runtest_call,
    "teardown": runner.pytest_runtest_teardown,
}

_tests: dict[int, list[str]] = {}  # by id: file, name, then what happened to it
_items: list[pytest.Item] = []  # keeps the ids above unique
_bodies: dict[int, list[object]] = {}  # by id: what the test runs
_done: set[tuple[int, str]] = set()  # by id: the phases that ended by themselves
_succeeded: set[int] = set()  # by id: what unittest called a success
_now: list[tuple[pytest.Item, str]] = []  # the phase that was entered last
_setups: list[list[BaseException | None]] = []  # of the fixtures being set up
_counts: dict[int, list[list[int]]] = {}  # by id of the code: starts and returns
_patterns: dict[str, list[str]] = {}  # in force before any code of the tree ran
_taken: set[str] = set()  # the options of those that were not, at some step
_cases: list[UnitTestCase] = []
_given: list[str] = []  # the arguments: the whole tree, and its testpaths
_files: list[str] = []  # the files among its testpaths, as patterns
_refused: list[list[str]] = []  # rows like a test's, for what is not collected
_replacing: list[str] = []
_skipped: list[list[str]] = []
_deciding: list[list[str]] = []
_options: list[list[str]] = []

_EVENTS = sys.monitoring.events.PY_START | sys.monitoring.events.PY_RETURN
# An id that no tool has by custom, else any other, but never that of coverage.
_FREE = [tool for tool in (4, 3, 5, 2, 0) if sys.monitoring.get_tool(tool) is None]
if not _FREE:
    raise ImportError("no free tool id")  # no record, which the gate reports
_TOOL = _FREE[0]
sys.monitoring.use_tool_id(_TOOL, _FILE.stem)

# The mark is in this module only, and nothing the tests start loads the plugin.
_FILE.write_text("", encoding="utf-8")
sys.path[:] = [entry for entry in sys.path if entry != str(_FILE.parent)]
os.environ.pop("PYTHONPATH", None)


def _relative(path: Path, config: pytest.Config) -> str:
    try:
        return path.relative_to(config.rootpath).as_posix()
    except ValueError:
        return ""


def _is_installed(node: Node) -> bool:
    """A node as pytest, or an installed plugin, makes it: no class of the tree."""
    kind = type(node)
    module = sys.modules.get(kind.__module__)
    file = getattr(module, "__file__", None)
    if file is None or getattr(module, kind.__qualname__, None) is not kind:
        return False
    return not _relative(Path(file), node.config) and "collect" not in vars(node)


def _codes(function: object) -> list[CodeType]:
    """The code of a function, then of every function it wraps (functools.wraps)."""
    found: list[CodeType] = []
    seen: list[object] = []
    while function is not None and not any(function is one for one in seen):
        seen.append(function)
        code = safe_getattr(function, "__code__", None)
        if isinstance(code, CodeType) and not any(code is one for one in found):
            found.append(code)
        partial = isinstance(function, functools.partial)
        function = safe_getattr(function, "func" if partial else "__wrapped__", None)
    return found


def _body(item: pytest.Item) -> list[object]:
    """What the item runs: its class, its function and the code, or its doctest."""
    function = getattr(item, "function", None)
    body: list[object] = [type(item), function, *_codes(function)]
    if isinstance(item, DoctestItem):
        body += [item.runner, *item.dtest.examples]
    return body


def _is_replaced(item: pytest.Item) -> bool:
    """Whether the tree takes the place of what runs a test of its class."""
    instance: object = getattr(item, "instance", None)
    if instance is None:
        return False
    names = frozenset({"__getattribute__"})
    if isinstance(item, TestCaseFunction):
        names = _MACHINERY
        own = vars(instance)
        if names & own.keys() - {"_outcome", "_cleanups"} or own.get("_cleanups"):
            return True
        if not isinstance(instance, unittest.TestCase):
            return True
    for base in type(instance).__mro__:
        members = [vars(base)[name] for name in names & vars(base).keys()]
        if not members or base.__module__ in sys.builtin_module_names:
            continue
        file = getattr(sys.modules.get(base.__module__), "__file__", None)
        codes = [code for member in members for code in _codes(member)]
        files = [str(file), *(code.co_filename for code in codes)]
        if file is None or any(_relative(Path(one), item.config) for one in files):
            return True
    return False


def _never_runs(item: pytest.Item) -> bool:
    """A test function whose call only makes a generator or a coroutine."""
    function = getattr(item, "function", None)
    if inspect.isgeneratorfunction(function):
        return True
    if not isinstance(item, TestCaseFunction):
        return False  # pytest fails an async test that nothing runs
    waits = inspect.iscoroutinefunction(function) and not any(
        base.__module__ == "unittest.async_case" for base in type(item.instance).__mro__
    )
    return waits or inspect.isasyncgenfunction(function)


def _check(item: pytest.Item) -> None:
    _note(item)
    before, now = _bodies[id(item)], _body(item)
    same = len(before) == len(now) and all(map(operator.is_, before, now))
    if not same or _is_replaced(item):
        _note(item, "call:replaced")


def _note(item: pytest.Item, event: str | None = None) -> None:
    row = _tests.get(id(item))
    if row is None:
        # The names of classes and function: the rest of an id is what parameters say.
        above = [n.name for n in item.listchain() if isinstance(n, pytest.Class)]
        name = getattr(item, "originalname", None) or item.name
        row = [_relative(item.path, item.config), "::".join([*above, str(name)])]
        _tests[id(item)] = row
        _items.append(item)
        _bodies[id(item)] = _body(item)
        if not all(map(_is_installed, item.listchain())):
            row.append("foreign")
        if _never_runs(item):
            row.append("call:replaced")
    if event is not None and event not in row[2:]:
        row.append(event)


def _kind(error: BaseException) -> str:
    if isinstance(error, pytest.xfail.Exception):
        return "xfailed"
    skips = (pytest.skip.Exception, unittest.SkipTest)
    return "skipped" if isinstance(error, skips) else "failed"


def _observing(name: str, kind: str) -> Callable[..., object]:
    """A method of the item as unittest's result, which notes what it is told."""
    original = getattr(TestCaseFunction, name)

    def observe(item: TestCaseFunction, *args: object, **kwargs: object) -> object:
        error = args[-1] if args else None
        if isinstance(error, tuple):
            error = cast("tuple[object, ...]", error)[1]  # as of sys.exc_info()
        error = getattr(error, "value", error)
        if id(item) not in _tests:
            pass  # of a pytest that a test runs
        elif name == "addSuccess":
            _succeeded.add(id(item))
        elif kind:
            _note(item, f"call:{kind}")
        elif isinstance(error, BaseException):
            _note(item, f"call:{_kind(error)}")
        return original(item, *args, **kwargs)

    return observe


for _name, _ending in _RESULTS.items():
    setattr(TestCaseFunction, _name, _observing(_name, _ending))


def _on_start(code: CodeType, _offset: int) -> None:
    for count in _counts.get(id(code), [])[-1:]:
        count[0] += 1


def _on_return(code: CodeType, _offset: int, _value: object) -> None:
    for count in _counts.get(id(code), [])[-1:]:
        count[1] += 1


sys.monitoring.register_callback(_TOOL, sys.monitoring.events.PY_START, _on_start)
sys.monitoring.register_callback(_TOOL, sys.monitoring.events.PY_RETURN, _on_return)


@contextmanager
def _watching(codes: list[CodeType]) -> Generator[list[list[int]]]:
    """How often each code starts and returns meanwhile; the innermost watch counts."""
    counts = [[0, 0] for _ in codes]
    for code, count in zip(codes, counts, strict=True):
        _counts.setdefault(id(code), []).append(count)
        sys.monitoring.set_local_events(_TOOL, code, _EVENTS)
    try:
        yield counts
    finally:
        for code in codes:
            _counts[id(code)].pop()
            if not _counts[id(code)]:
                del _counts[id(code)]
                sys.monitoring.set_local_events(_TOOL, code, 0)


def _ran(item: pytest.Item, counts: list[list[int]]) -> bool:
    """The test's own code started and always returned; what it wraps did so once."""
    if isinstance(item, TestCaseFunction) and id(item) not in _succeeded:
        return False
    own = all(started == returned for started, returned in counts[:1])
    return own and all(returned for _started, returned in counts)


def _is_at(node: Node, hook: str, plugin: object, place: int) -> bool:
    """Whether a wrapper of ours is still the first (-1) or the last (0) of a hook."""
    impls = getattr(node.ihook, hook).get_hookimpls()
    wrappers = [impl.plugin for impl in impls if impl.wrapper or impl.hookwrapper]
    own = _PHASES.get(hook.removeprefix("pytest_runtest_"))
    reached = own is None or any(impl.function is own for impl in impls)
    return reached and wrappers[place] is plugin


def _has_overrides(item: pytest.Item) -> bool:
    return any(_OVERRIDES & vars(node).keys() for node in item.listchain())


@contextmanager
def _phase(item: pytest.Item, when: str, plugin: object) -> Generator[None]:
    """Notes what leaves a phase, inside every hook of the tree, or that it is done."""
    _now[:] = [(item, when)]
    if _has_overrides(item) or not _is_at(item, f"pytest_runtest_{when}", plugin, 0):
        _note(item, f"{when}:replaced")
    try:
        yield
        _done.add((id(item), when))
    except (pytest.exit.Exception, KeyboardInterrupt):
        raise  # ends the run: this test did not run to its end
    except BaseException as error:
        _note(item, f"{when}:{_kind(error)}")  # a hook of the tree may swallow it
        raise
    finally:
        if _has_overrides(item):
            _note(item, f"{when}:replaced")


def _was_to_fail(item: pytest.Item, *, raised: bool) -> bool:
    """An active xfail mark, or unittest.expectedFailure (which raises when it passes)."""
    if not raised:
        return item.stash.get(xfailed_key, None) is not None
    places = (getattr(item, "obj", None), getattr(item, "cls", None))
    return any(
        getattr(place, "__unittest_expecting_failure__", False) for place in places
    )


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    # Before any conftest.py is loaded. The tree's own testpaths are kept: they name the
    # folders whose conftest.py is loaded at the start. pytest runs each test once.
    paths: list[str] = early_config.getini("testpaths")
    root = os.path.realpath(early_config.rootpath)
    named = [sorted(glob.glob(path, recursive=True)) for path in paths]
    for found in map(os.path.normpath, (name for names in named for name in names)):
        real = Path(os.path.realpath(found))
        if found in (".", *_given) or not real.is_relative_to(root):
            continue
        _given.append(found)
        if real.is_file():
            _files.append(glob.escape(os.path.abspath(found)))
    paths[:] = [".", *map(glob.escape, _given)]
    _given.insert(0, ".")

    # pytest has read the tree's value, from the file and in the order it reads them.
    for name, defaults in _PATTERNS.items():
        for pattern in (*defaults, *(_files if name == "python_files" else ())):
            if pattern not in early_config.getini(name):
                early_config.addinivalue_line(name, pattern)
        _patterns[name] = [str(pattern) for pattern in early_config.getini(name)]


def _see_options(config: pytest.Config) -> None:
    """At every step of the collection: what was in force at the start still is."""
    for name, patterns in _patterns.items():
        if not set(map(str, config.getini(name))).issuperset(patterns):
            _taken.add(name)
    if not config.getini("collect_imported_tests"):
        _taken.add("collect_imported_tests")


def _selects(option: str, name: str) -> bool:
    """As pytest matches the name of a member, by the patterns of the start."""
    return any(
        name.startswith(pattern)
        or (not {*"*?["}.isdisjoint(pattern) and fnmatch.fnmatch(name, pattern))
        for pattern in _patterns[option]
    )


def _is_test(name: str, value: object) -> bool:
    """What pytest takes for a test function: by its name, or __test__ = True."""
    wanted = safe_getattr(value, "__test__", None)
    if wanted is not True and not _selects("python_functions", name):
        return False
    if isinstance(value, staticmethod | classmethod):
        value = safe_getattr(value, "__func__", None)
    fixture = fixtures.getfixturemarker(value) is not None
    return callable(value) and not fixture and bool(wanted is None or wanted)


def _refuse(collector: pytest.Collector, name: str) -> None:
    path = _relative(collector.path, collector.config)
    _refused.append([path, name, "foreign", "call:refused"])


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collect_file(
    file_path: Path, parent: pytest.Collector
) -> Generator[None, list[pytest.Collector], list[pytest.Collector]]:
    _see_options(parent.config)
    found = yield
    if file_path.suffix == ".py" and not all(map(_is_installed, found)):
        _replacing[:] = ["pytest_collect_file"]
    return found


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_pycollect_makeitem(
    collector: pytest.Module | pytest.Class, name: str, obj: object
) -> Generator[None, object, object]:
    _see_options(collector.config)
    found = yield
    if isinstance(found, UnitTestCase):
        _cases.append(found)
    elif not safe_isclass(obj):
        if not found and _is_test(name, obj):
            # pytest only warns about an attribute that can be called and is no function.
            if isinstance(collector, pytest.Class):
                _refuse(collector, collector.name)
            elif _codes(obj):
                _refuse(collector, name)
    elif isinstance(obj, type) and safe_getattr(obj, "__test__", True):
        if type(found) is pytest.Class:
            # And about a class that has a constructor.
            made = any(
                getattr(obj, key, None) != getattr(object, key)
                for key in ("__init__", "__new__")
            )
            members = [pair for base in obj.__mro__ for pair in vars(base).items()]
            if made and any(_is_test(key, value) for key, value in members):
                _refuse(collector, name)
        elif not found and not inspect.isabstract(obj):
            wanted = safe_getattr(obj, "__test__", None) is True
            wanted = wanted or issubclass(obj, unittest.TestCase)
            if wanted or _selects("python_classes", name):
                _refuse(collector, name)
    return found


def _see_case(case: UnitTestCase) -> None:
    """unittest selects by a name that python_functions does not change."""
    kind: type = case.obj
    items = [i for i in _items if getattr(i, "cls", None) is kind]
    there = {getattr(i, "originalname", None) for i in items if i.path == case.path}
    for name in {name for base in kind.__mro__ for name in vars(base)} - there:
        value = safe_getattr(kind, name, None)
        wanted = all(safe_getattr(one, "__test__", True) for one in (kind, value))
        if wanted and name.startswith("test") and callable(value):
            _refuse(case, case.name)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_itemcollected(item: pytest.Item) -> Generator[None, object, object]:
    _note(item)
    return (yield)


@pytest.hookimpl(tryfirst=True)
def pytest_deselected(items: list[pytest.Item]) -> None:
    for item in items:
        _note(item, "deselected")


@pytest.hookimpl(tryfirst=True)
def pytest_collectreport(report: pytest.CollectReport) -> None:
    if report.skipped:
        _skipped.append([report.nodeid.split("::")[0]])


@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session: pytest.Session) -> None:
    config = session.config
    _see_options(config)
    _options[:] = [
        [name, *_patterns.get(name, ()), *map(str, config.getini(name))]
        for name in _OPTIONS
    ]
    _options.append(["taken", *sorted(_taken)])
    _options.append(["doctest_encoding", str(config.getini("doctest_encoding"))])
    for case in _cases:
        _see_case(case)
    # The tree's testpaths may only add: the files that arguments other than the gate's
    # own name, or an empty text when the whole tree is not among them.
    other = [arg.split("::")[0] for arg in config.args if arg not in _given]
    if config.args != _given or not session.isinitpath(config.rootpath):
        other.append("")
    _options.append(["testpaths", *other])
    for name in (*_DECIDING, *_replacing):
        for hook in getattr(config.hook, name).get_hookimpls():
            code = getattr(hook.function, "__code__", None)
            path = _relative(Path(code.co_filename), config) if code else ""
            if path or code is None:
                _deciding.append([path, name])


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> Generator[None, object, object]:
    # Registered after every conftest.py, so these wrappers are the first and the last.
    session.config.pluginmanager.register(_Inner())
    session.config.pluginmanager.register(_Outer())
    try:
        return (yield)
    finally:
        # The teardown of the last test has finished every fixture that was left.
        if _now and vars(session)["_setupstate"].stack:
            _note(_now[-1][0], "teardown:unfinished")
        if sys.monitoring.get_tool(_TOOL) == _FILE.stem:
            sys.monitoring.free_tool_id(_TOOL)


class _Inner:
    """Inside every wrapper of the tree: how a phase, or a fixture's setup, ended."""

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_setup(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        with _phase(item, "setup", self):
            return (yield)

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, object, object]:
        _check(item)
        body = _bodies[id(item)]
        codes = [part for part in body if isinstance(part, CodeType)]
        examples = sum(isinstance(part, Example) for part in body)
        doctests = item.runner if isinstance(item, DoctestItem) else None
        tries = doctests.tries if doctests else 0
        _succeeded.discard(id(item))
        try:
            with _phase(item, "call", self), _watching(codes) as counts:
                result = yield
                if not _ran(item, counts):
                    _note(item, "call:unfinished")
                if doctests and doctests.tries - tries != examples:
                    _note(item, "call:skipped")
                return result
        finally:
            _check(item)

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_teardown(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        with _phase(item, "teardown", self):
            return (yield)

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_fixture_setup(
        self, request: pytest.FixtureRequest
    ) -> Generator[None, object, object]:
        last = _is_at(request.node, "pytest_fixture_setup", self, 0)
        error: BaseException | None = None
        started = 0
        try:
            with _watching(_codes(fixtures.pytest_fixture_setup)) as counts:
                result = yield
                started = counts[0][0]
                return result
        except BaseException as raised:
            error = raised
            raise
        finally:
            # A hook of the tree may come before pytest's own, which then never runs.
            if last and (error is not None or started):
                _setups[-1].append(error)


class _Outer:
    """Outside every wrapper of the tree: what pytest gets to see."""

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_fixture_setup(
        self, request: pytest.FixtureRequest
    ) -> Generator[None, object, object]:
        first = _is_at(request.node, "pytest_fixture_setup", self, -1)
        inside: list[BaseException | None] = []
        _setups.append(inside)
        error: BaseException | None = None
        try:
            return (yield)
        except BaseException as raised:
            error = raised
            raise
        finally:
            _setups.pop()
            for item, when in _now:
                if not inside or not first:
                    _note(item, f"{when}:replaced")
                elif inside[0] is not None and inside[0] is not error:
                    _note(item, f"{when}:{_kind(inside[0])}")

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[None]
    ) -> Generator[None, pytest.TestReport, pytest.TestReport]:
        if not _is_at(item, "pytest_runtest_makereport", self, -1):
            _note(item, f"{call.when}:replaced")
        before = call.excinfo
        report = yield
        raised = call.excinfo or before
        if hasattr(report, "wasxfail"):
            kind = "xfailed" if raised else "xpassed"
        elif raised:
            kind = _kind(raised.value)
        elif report.outcome == "passed":
            kind = "passed"
        else:
            kind = "failed"
        # A strict xfail that passes is a failure, and a hook may hide any xpass.
        undecided = kind in ("passed", "failed") and call.when == "call"
        if undecided and _was_to_fail(item, raised=raised is not None):
            kind = "xpassed"
        _note(item, f"{call.when}:{kind}")
        return report


@atexit.register
def _write() -> None:
    if os.getpid() != _PROCESS:
        return  # a fork of the test process
    for key, row in _tests.items():
        row += [f"{when}:unfinished" for when in _PHASES if (key, when) not in _done]
    record = {
        "tests": [*_tests.values(), *_refused],
        "skipped": _skipped,
        "deciding": _deciding,
        "options": _options,
        "end": _MARK,
    }
    try:
        with _FILE.open("r+", encoding="utf-8") as handle:
            if not handle.read(1):
                handle.write(json.dumps(record))
    except OSError:
        return  # no record, which the gate reports
