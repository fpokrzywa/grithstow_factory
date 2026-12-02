"""Wrappers for the external T0 tools: ruff, pyright, pytest and gitleaks.

A tool that is missing, crashes, times out, leaves no complete report, or whose exit
code disagrees with its findings gives status ERROR, which blocks like FAIL. Nothing
here ever skips a gate. Tools read copies of the commit and start in an empty folder,
with an allow-listed environment (grithstow.gates.environment).

What a tool prints quotes the files it read. So a finding keeps the rule, the line and a
path that is really in the commit; the tool's own words are dropped, stderr included.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import cast

from grithstow.gates.checkout import Workspace, export_files, printable_path
from grithstow.gates.collected import OPTIONS, Recorder, is_passed, record_findings
from grithstow.gates.environment import ToolRun, run_command
from grithstow.gates.gitleaks_rules import GITLEAKS_RULE_IDS
from grithstow.gates.models import (
    Finding,
    GateError,
    GateName,
    GateResult,
    GateStatus,
)

# What a rule name may be for each tool, so that a field holding anything else (a
# credential, say) becomes the fixed fallback. ruff: only the codes the pinned ruff
# lists (_ruff_codes), a list of nothing but codes of their form. gitleaks: only the ids
# of its own release (gitleaks_rules.py; our config adds none). pyright: only its own
# rules, listed.
_RUFF_CODE = re.compile(r"[A-Z]{1,5}[0-9]{3,4}", re.ASCII)
_GITLEAKS_RULE = GITLEAKS_RULE_IDS
_PYRIGHT_RULES = (
    "reportAbstractUsage",
    "reportArgumentType",
    "reportAssertAlwaysTrue",
    "reportAssertTypeFailure",
    "reportAssignmentType",
    "reportAttributeAccessIssue",
    "reportCallInDefaultInitializer",
    "reportCallIssue",
    "reportConstantRedefinition",
    "reportDeprecated",
    "reportDuplicateImport",
    "reportFunctionMemberAccess",
    "reportGeneralTypeIssues",
    "reportImplicitOverride",
    "reportImplicitStringConcatenation",
    "reportImportCycles",
    "reportIncompatibleMethodOverride",
    "reportIncompatibleVariableOverride",
    "reportIncompleteStub",
    "reportInconsistentConstructor",
    "reportInconsistentOverload",
    "reportIndexIssue",
    "reportInvalidStringEscapeSequence",
    "reportInvalidStubStatement",
    "reportInvalidTypeArguments",
    "reportInvalidTypeForm",
    "reportInvalidTypeVarUse",
    "reportMatchNotExhaustive",
    "reportMissingImports",
    "reportMissingModuleSource",
    "reportMissingParameterType",
    "reportMissingSuperCall",
    "reportMissingTypeArgument",
    "reportMissingTypeStubs",
    "reportNoOverloadImplementation",
    "reportOperatorIssue",
    "reportOptionalCall",
    "reportOptionalContextManager",
    "reportOptionalIterable",
    "reportOptionalMemberAccess",
    "reportOptionalOperand",
    "reportOptionalSubscript",
    "reportOverlappingOverload",
    "reportPossiblyUnbound",
    "reportPrivateImportUsage",
    "reportPrivateUsage",
    "reportPropertyTypeMismatch",
    "reportRedeclaration",
    "reportReturnType",
    "reportSelfClsParameterName",
    "reportShadowedImports",
    "reportTypeCommentUsage",
    "reportTypedDictNotRequiredAccess",
    "reportUnboundVariable",
    "reportUndefinedVariable",
    "reportUnhashable",
    "reportUninitializedInstanceVariable",
    "reportUnknownArgumentType",
    "reportUnknownLambdaType",
    "reportUnknownMemberType",
    "reportUnknownParameterType",
    "reportUnknownVariableType",
    "reportUnnecessaryCast",
    "reportUnnecessaryComparison",
    "reportUnnecessaryContains",
    "reportUnnecessaryIsInstance",
    "reportUnnecessaryTypeIgnoreComment",
    "reportUnreachable",
    "reportUnsupportedDunderAll",
    "reportUntypedBaseClass",
    "reportUntypedClassDecorator",
    "reportUntypedFunctionDecorator",
    "reportUntypedNamedTuple",
    "reportUnusedCallResult",
    "reportUnusedClass",
    "reportUnusedCoroutine",
    "reportUnusedExcept",
    "reportUnusedExpression",
    "reportUnusedFunction",
    "reportUnusedImport",
    "reportUnusedVariable",
    "reportWildcardImportFromLibrary",
)
_PYRIGHT_RULE = re.compile("|".join(_PYRIGHT_RULES))
_VERSION = re.compile(r"(?:[A-Za-z]+ +)?v?(\d+(?:\.\d+){1,3})(?=[^\d.]|$)")


@dataclass(slots=True)
class Outcome:
    status: GateStatus
    tool: str
    tool_version: str = ""
    findings: list[Finding] = field(default_factory=lambda: list[Finding]())
    detail: str = ""
    coverage_pct: float | None = None


def _reported_path(workspace: Workspace, path: str, root: Path) -> str | None:
    """A path a tool printed, if it is a file of the copy it was given."""
    try:
        rel = Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        rel = path.replace("\\", "/")
    return workspace.snapshot.known(rel)


def _rule(
    prefix: str, name: object, default: str, known: re.Pattern[str] | frozenset[str]
) -> str:
    """`prefix.name`, if the name a tool printed is one of that tool's rules."""
    fits = isinstance(name, str) and (
        name in known
        if isinstance(known, frozenset)
        else known.fullmatch(name) is not None
    )
    return f"{prefix}.{name if fits else default}"


def _failure(run: ToolRun | None, name: str) -> str:
    if run is None:
        return f"{name} did not run or timed out"
    return f"{name} exited {run.returncode}"


def _timed(gate: GateName, work: Callable[[], Outcome]) -> GateResult:
    started = time.monotonic()
    try:
        outcome = work()
    except GateError as exc:
        outcome = Outcome(
            GateStatus.ERROR, "grithstow", findings=list(exc.findings), detail=str(exc)
        )
    except Exception as exc:  # a crashing tool is an ERROR, not a pass
        outcome = Outcome(
            GateStatus.ERROR, "grithstow", detail=f"crashed ({type(exc).__name__})"
        )
    return GateResult(
        gate=gate,
        status=outcome.status,
        tool=outcome.tool,
        tool_version=outcome.tool_version,
        seconds=time.monotonic() - started,
        findings=tuple(outcome.findings),
        detail=outcome.detail,
    )


def _error(
    tool: str, detail: str, version: str = "", findings: Iterable[Finding] = ()
) -> Outcome:
    return Outcome(GateStatus.ERROR, tool, version, list(findings), detail)


def _agreed(
    tool: str, version: str, exit_code: int, findings: list[Finding]
) -> Outcome:
    """PASS or FAIL when exit code 0 or 1 says the same as the findings; else ERROR."""
    if exit_code == 0 and not findings:
        return Outcome(GateStatus.PASS, tool, version)
    if exit_code == 1 and findings:
        return Outcome(GateStatus.FAIL, tool, version, findings)
    return _error(
        tool,
        f"{tool} exited {exit_code} with {len(findings)} findings: they disagree",
        version,
        findings,
    )


class _ReportError(Exception):
    """A tool's output does not have the shape it must have."""


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _ReportError
    return cast("dict[str, object]", value)


def _objects(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise _ReportError
    return [_object(item) for item in cast("list[object]", value)]


def _string(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise _ReportError
    return value


def _number(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise _ReportError
    return value


def _json(text: str) -> object:
    try:
        return cast("object", json.loads(text))
    except (ValueError, RecursionError) as exc:
        raise _ReportError from exc


def _python(workspace: Workspace) -> str:
    py = workspace.host.python()
    # The interpreter, and the environment it imports the tools from.
    for path in (Path(py), Path(py).parent.parent):
        if workspace.snapshot.is_tracked(path):
            raise GateError("refusing to run python: the checkout tracks it")
    return py


def _probe(workspace: Workspace, argv: list[str], *, sealed: bool) -> str | None:
    """The version number a tool prints; None when it is missing or prints none."""
    host = workspace.host
    env = host.sealed_environment() if sealed else host.environment()
    run = run_command(argv, cwd=host.neutral, env=env)
    if run is None or run.returncode != 0:
        return None
    for line in (run.stdout + "\n" + run.stderr).splitlines():
        match = _VERSION.match(line.strip())
        if match:
            return match[1]
    return None


# ruff ----------------------------------------------------------------------------


def _ruff_codes(workspace: Workspace, py: str) -> frozenset[str]:
    """The rule codes ruff itself lists; GateError unless the list is complete."""
    host = workspace.host
    argv = [py, "-m", "ruff", "rule", "--all", "--output-format", "json"]
    run = run_command(argv, cwd=host.neutral, env=host.environment())
    if run is None or run.returncode != 0:
        raise GateError(_failure(run, "ruff rule"))
    if run.stderr.strip():
        raise GateError("ruff rule gave a warning, so its list may be incomplete")
    try:
        # A rule that has no code yet is listed with null.
        listed = [item.get("code", "") for item in _objects(_json(run.stdout))]
        codes = frozenset(_string(code) for code in listed if code is not None)
        if not codes or not all(map(_RUFF_CODE.fullmatch, codes)):
            raise _ReportError
    except _ReportError:
        raise GateError("ruff rule printed an unreadable list") from None
    return codes


def _ruff_findings(
    workspace: Workspace, text: str, rule: Callable[[object], str], message: str
) -> list[Finding]:
    """Findings of one JSON report; _ReportError unless it is a complete list."""
    tree = workspace.tree()
    return [
        Finding(
            rule=rule(item.get("code")),
            path=_reported_path(workspace, _string(item.get("filename")), tree),
            line=_number(_object(item.get("location")).get("row")),
            message=message,
        )
        for item in _objects(_json(text))
    ]


def _lint(workspace: Workspace, factory_root: Path) -> Outcome:
    py = _python(workspace)
    version = _probe(workspace, [py, "-m", "ruff", "--version"], sealed=False)
    if version is None:
        return _error("ruff", "ruff is not installed: tool missing")
    tree = workspace.tree()
    # The factory's config for the copy: its own source roots, nothing excluded, and no
    # ignore file of the tree.
    options = [
        "--output-format",
        "json",
        "--no-cache",
        "--no-respect-gitignore",
        "--config",
        str(factory_root / "pyproject.toml"),
        "--config",
        f"src = ['{tree.as_posix()}', '{(tree / 'src').as_posix()}']",
        "--config",
        "exclude = []",
        str(tree),
    ]
    host = workspace.host
    findings: list[Finding] = []

    @cache
    def codes() -> frozenset[str]:
        return _ruff_codes(workspace, py)

    # `check` names a rule per finding; `format --check` has the one rule.
    runs: tuple[tuple[str, list[str], Callable[[object], str], str], ...] = (
        (
            "ruff check",
            ["check"],
            lambda code: _rule("lint", code, "syntax", codes()),
            "ruff reports this rule here",
        ),
        (
            "ruff format",
            ["format", "--check"],
            lambda _code: "lint.format",
            "file is not formatted",
        ),
    )
    for name, command, rule, message in runs:
        run = run_command(
            [py, "-m", "ruff", *command, *options],
            cwd=host.neutral,
            env=host.environment(),
        )
        if run is None or run.returncode not in (0, 1):
            return _error("ruff", _failure(run, name), version, findings)
        if run.stderr.strip():
            detail = f"{name} gave a warning, so its report may be incomplete"
            return _error("ruff", detail, version, findings)
        # `format --check` may say nothing at all when there is nothing to change.
        silent = not run.stdout.strip() and command[0] == "format"
        try:
            found = _ruff_findings(
                workspace, "[]" if silent else run.stdout, rule, message
            )
        except _ReportError:
            detail = f"{name} printed an unreadable report"
            return _error("ruff", detail, version, findings)
        findings.extend(dict.fromkeys(found))
        outcome = _agreed("ruff", version, run.returncode, found)
        if outcome.status is GateStatus.ERROR:
            return _error("ruff", outcome.detail, version, findings)
    status = GateStatus.FAIL if findings else GateStatus.PASS
    return Outcome(status, "ruff", version, findings)


# pyright -------------------------------------------------------------------------


def _pyright_config(factory_root: Path, tree: Path, folders: list[str]) -> str:
    """The factory's pyright settings, with every path pointing into the copy.

    Left as they are, include and extraPaths would name the running factory's own
    source, so a tree would be checked against code that is not in the commit.
    """
    try:
        text = (factory_root / "pyproject.toml").read_text(encoding="utf-8")
        tool: object = tomllib.loads(text).get("tool")
        settings = dict(_object(_object(tool).get("pyright")))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, _ReportError) as exc:
        raise GateError("the factory has no readable [tool.pyright] settings") from exc
    extra = settings.get("extraPaths")
    paths = cast("list[object]", extra) if isinstance(extra, list) else []
    roots = [f"{tree.name}/{item}" for item in paths]
    settings.update(
        {
            "include": [f"{tree.name}/{name}" for name in folders],
            "exclude": [],
            "ignore": [],
            "extraPaths": roots,
            "executionEnvironments": [{"root": tree.name, "extraPaths": roots}],
        }
    )
    return json.dumps(settings)


_SEVERITIES = frozenset({"error", "warning", "information"})


def _types(workspace: Workspace, factory_root: Path) -> Outcome:
    py = _python(workspace)
    version = _probe(workspace, [py, "-m", "pyright", "--version"], sealed=False)
    if version is None:
        return _error("pyright", "pyright is not installed: tool missing")
    tree = workspace.tree()
    folders = [name for name in ("src", "tests") if (tree / name).is_dir()]
    if not folders:
        return _error("pyright", "nothing to check: no src or tests folder", version)
    config = tree.parent / "pyrightconfig.json"
    config.write_text(_pyright_config(factory_root, tree, folders), encoding="utf-8")
    host = workspace.host
    try:
        run = run_command(
            [
                py,
                "-m",
                "pyright",
                "--outputjson",
                "--project",
                str(config),
                "--pythonpath",
                py,
            ],
            cwd=host.neutral,
            env=host.environment(),
            timeout=1800,
        )
    finally:
        config.unlink(missing_ok=True)
    if run is None or run.returncode not in (0, 1):
        return _error("pyright", _failure(run, "pyright"), version)
    findings: list[Finding] = []
    try:
        data = _object(_json(run.stdout))
        for item in _objects(data.get("generalDiagnostics")):
            severity = _string(item.get("severity"))
            if severity not in _SEVERITIES:
                raise _ReportError
            if severity != "error":
                continue
            where = item.get("range")
            line = None
            if where is not None:
                start = _object(_object(where).get("start"))
                line = _number(start.get("line")) + 1
            findings.append(
                Finding(
                    rule=_rule("types", item.get("rule"), "error", _PYRIGHT_RULE),
                    path=_reported_path(workspace, _string(item.get("file")), tree),
                    line=line,
                    message="pyright reports this rule here",
                )
            )
        summary = _object(data.get("summary"))
        errors, analyzed = (
            _number(summary.get("errorCount")),
            _number(summary.get("filesAnalyzed")),
        )
        if errors != len(findings):
            return _error("pyright", "pyright's count disagrees", version, findings)
        if analyzed < 1:
            return _error("pyright", "pyright analyzed no file", version, findings)
    except _ReportError:
        return _error("pyright", "pyright printed an unreadable report", version)
    return _agreed("pyright", version, run.returncode, findings)


# pytest --------------------------------------------------------------------------

_COUNT = (
    r"\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?"
    r"|subtests passed)"
)
_SUMMARY = re.compile(
    rf"^(?:=+ )?(?P<counts>{_COUNT}(?:, {_COUNT})*)"
    r"(?: in [0-9.]+s(?: \([0-9:, a-z]+\))?)?(?: =+)?$"
)
_FAILED_LINE = re.compile(r"^(FAILED|ERROR|SUBFAILED)(?:[([].*?[)\]])? (.+?)(?:::.*)?$")


def _pytest_counts(output: str) -> dict[str, int] | None:
    """The last line as counts (`error` and `warning` in the singular), if it is one."""
    lines = output.strip().splitlines()
    match = _SUMMARY.match(lines[-1].strip()) if lines else None
    if match is None:
        return None
    counts: dict[str, int] = {}
    for part in match["counts"].split(", "):
        number, word = part.split(" ", 1)
        counts[word.removesuffix("s") if word != "passed" else word] = int(number)
    return counts


def _coverage_config(target: Path, source: Path, data_file: Path) -> None:
    """Coverage settings of the gate, not of the tree.

    `patch = subprocess` also measures the Python processes the tests start, as long as
    the test passes its environment on.
    """
    target.write_text(
        "[run]\n"
        "branch = true\n"
        "parallel = true\n"
        f"data_file = {data_file.as_posix()}\n"
        "patch = subprocess\n"
        f"source =\n    {source.as_posix()}\n",
        encoding="utf-8",
    )


def _percent(summary: object) -> float:
    value = _object(summary).get("percent_covered")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _ReportError
    percent = float(value)
    if not math.isfinite(percent) or not 0 <= percent <= 100:
        raise _ReportError
    return percent


def _coverage_percent(report: Path) -> float | None:
    try:
        data = _object(_json(report.read_text(encoding="utf-8")))
        return _percent(data.get("totals"))
    except (OSError, UnicodeDecodeError, _ReportError):
        return None


def _file_coverage(workspace: Workspace) -> dict[str, float]:
    report = workspace.work / "cov" / "coverage.json"
    clone = workspace.work / "t"
    data = _object(_json(report.read_text(encoding="utf-8")))
    files: dict[str, float] = {}
    for path, record in _object(data.get("files")).items():
        try:
            rel = (clone / path).resolve().relative_to(clone.resolve()).as_posix()
        except ValueError:
            continue
        files[rel] = _percent(_object(record).get("summary"))
    return files


def _coverage_check(workspace: Workspace, head: Outcome) -> Outcome:
    if not workspace.base_sha or head.status is not GateStatus.PASS:
        return head
    base_files = workspace.base_files()
    touched = [
        entry.path
        for entry in workspace.snapshot.entries
        if entry.path.startswith("src/")
        and entry.path.endswith(".py")
        and entry.sha != base_files.get(entry.path)
    ]
    if not touched:
        return head
    changes = workspace.git.run(
        workspace.history(),
        "diff",
        "--name-status",
        "-z",
        "--find-renames",
        "--diff-filter=R",
        "refs/heads/base",
        "refs/heads/gate",
        "--",
        own=True,
    )
    fields = changes.split(b"\0")[:-1]
    renames = {
        new.decode("utf-8", "surrogateescape"): old.decode("utf-8", "surrogateescape")
        for _, old, new in zip(fields[::3], fields[1::3], fields[2::3], strict=True)
        if old.startswith(b"src/") and old.endswith(b".py")
    }
    origins = {path: renames.get(path, path) for path in touched}
    try:
        files = _file_coverage(workspace)
        baseline: dict[str, float] = {}
        if any(origin in base_files for origin in origins.values()):
            base = workspace.base_workspace()
            result = _tests(base)
            if result.status is not GateStatus.PASS:
                return _error(
                    "pytest", "the base tests did not pass", head.tool_version
                )
            baseline = _file_coverage(base)
    except (OSError, UnicodeError, _ReportError):
        return _error(
            "pytest", "no complete per-file coverage report", head.tool_version
        )
    findings: list[Finding] = []
    for path, origin in origins.items():
        existing = origin in base_files
        target = baseline.get(origin, 0.0) if existing else 80.0
        if files.get(path, 0.0) < target:
            findings.append(
                Finding(
                    rule="tests.coverage_drop" if existing else "tests.coverage_new",
                    path=printable_path(path),
                    line=None,
                    message="coverage is below the base or new-file minimum",
                )
            )
    return (
        replace(head, status=GateStatus.FAIL, findings=findings) if findings else head
    )


def _tests(workspace: Workspace) -> Outcome:
    py = _python(workspace)
    version = _probe(workspace, [py, "-m", "pytest", "--version"], sealed=True)
    if version is None:
        return _error("pytest", "pytest is not installed: tool missing")
    clone = workspace.test_checkout()
    scratch = workspace.work / "cov"
    scratch.mkdir()
    source = clone / "src" if (clone / "src").is_dir() else clone
    rcfile, cov_json = scratch / "coveragerc", scratch / "coverage.json"
    _coverage_config(rcfile, source, scratch / "data")
    recorder = Recorder(workspace.work)
    run = run_command(
        [
            py,
            "-m",
            "pytest",
            "-q",
            "--color=no",
            "-p",
            "no:cacheprovider",
            *recorder.options,
            *OPTIONS,
            "--strict-markers",
            "-rfE",
            f"--rootdir={clone}",
            f"--cov={source}",
            f"--cov-config={rcfile}",
            f"--cov-report=json:{cov_json}",
        ],
        cwd=clone,
        env=workspace.host.sealed_environment(recorder.environment),
        timeout=10800,
    )
    if run is None:
        return _error("pytest", _failure(run, "pytest"), version)
    findings = [
        Finding(
            rule="tests.modified_tree",
            path=item.path,
            line=None,
            message=f"a test changed the tree: {item.message}",
        )
        for item in workspace.changed_in(clone)
    ]
    counts = {} if run.returncode == 5 else _pytest_counts(run.stdout)
    red = counts.get("failed", 0) + counts.get("error", 0) if counts else 0
    if run.returncode == 5:
        findings.append(_test_finding("tests.none", "no tests collected"))
    elif red:
        findings.extend(_failed_tests(workspace, run.stdout, red))
    elif counts is not None and not counts.get("passed", 0):
        findings.append(_test_finding("tests.none", "no test passed"))
    record = recorder.read()
    if record is not None:
        named = ("tests.failed", "tests.error")
        failing = frozenset(item.path for item in findings if item.rule in named)
        findings.extend(record_findings(record, workspace.snapshot, clone, failing))
    if run.returncode not in (0, 1, 5):
        return _error("pytest", _failure(run, "pytest"), version, findings)
    if record is None:
        detail = "pytest left no complete record of the tests"
        return _error("pytest", detail, version, findings)
    coverage = _coverage_percent(cov_json)
    summary = ", ".join(f"{number} {word}" for word, number in (counts or {}).items())
    detail = summary or "no tests"
    if coverage is None or counts is None:
        # A run that was stopped early prints no summary and leaves no coverage.
        if any(item.rule == "tests.not_run" for item in findings):
            detail = "not every collected test ran to its end; no coverage"
            return Outcome(GateStatus.FAIL, "pytest", version, findings, detail)
        if counts is None:
            detail = "pytest printed no summary line"
        else:
            detail = f"{detail}; no complete coverage report"
        return _error("pytest", detail, version, findings)
    if (run.returncode == 1) != (red > 0):
        detail = f"pytest exited {run.returncode} with {red} failures: they disagree"
        return _error("pytest", detail, version, findings)
    if not findings and sum(map(is_passed, record.tests)) != counts["passed"]:
        detail = "pytest's count of passed tests and the record disagree"
        return _error("pytest", detail, version)
    return Outcome(
        GateStatus.FAIL if findings else GateStatus.PASS,
        "pytest",
        version,
        findings,
        f"{detail}; coverage {coverage:.2f}%",
        coverage,
    )


def _test_finding(rule: str, message: str, path: str | None = None) -> Finding:
    return Finding(rule=rule, path=path, line=None, message=message)


def _failed_tests(workspace: Workspace, output: str, expected: int) -> list[Finding]:
    """The FAILED and ERROR lines; one unnamed finding when some are missing.

    Only the file is kept. A test id can hold a parameter, and the rest of the line is
    the failure message; both are what the test file says.
    """
    findings: list[Finding] = []
    for line in output.splitlines():
        match = _FAILED_LINE.match(line)
        if match:
            broken = match[1] == "ERROR"
            path = match[2].split(" - ", 1)[0].replace("\\", "/")
            findings.append(
                _test_finding(
                    "tests.error" if broken else "tests.failed",
                    "a test file or fixture has an error" if broken else "a test fails",
                    workspace.snapshot.known(path),
                )
            )
    if len(findings) < expected:
        message = f"{expected} tests failed, {len(findings)} are named"
        findings.append(_test_finding("tests.failed", message))
    return findings


# gitleaks ------------------------------------------------------------------------

# What gitleaks may log in a complete scan: progress, and that it found something.
# Everything else (a git error, a skipped file) leaves files out, with exit code 0.
_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_LOG_LINE = re.compile(r"\S+ (?:(?:INF|DBG|TRC) .*|WRN leaks found: \d+)")
_COMMITS = re.compile(r"\S+ INF (\d+) commits? scanned\.?")

# Read every change as text (no "binary" attribute, external diff or converter of the
# tree) and show merges against each parent.
_LOG_OPTIONS = "--text --no-ext-diff --no-textconv --diff-merges=separate"


@dataclass(frozen=True, slots=True)
class _NeutralHistory:
    """Every blob to certify under a neutral name, in one commit of the bare history."""

    paths: dict[str, str]
    metadata: dict[str, str | None]


_KINDS = frozenset({"blob", "tree", "commit", "tag"})


def _revisions(workspace: Workspace) -> list[str]:
    return ["refs/heads/gate", *(["^refs/heads/base"] if workspace.base_sha else [])]


def _introduced_blobs(workspace: Workspace) -> dict[str, str]:
    """Blob -> path for every file version in base..HEAD, deleted ones included."""
    git, history = workspace.git, workspace.history()
    wanted = _revisions(workspace)
    listed = git.run(history, "rev-list", "--objects", *wanted, own=True)
    names: dict[str, str] = {}
    for row in listed.splitlines():
        sha, _, name = row.partition(b" ")
        names[sha.decode("ascii")] = name.decode("utf-8", errors="replace")
    kinds = git.run(
        history,
        "cat-file",
        "--batch-check=%(objectname) %(objecttype)",
        stdin="".join(f"{sha}\n" for sha in names).encode("ascii"),
        own=True,
    )
    rows = [row.split() for row in kinds.decode("ascii").splitlines()]
    if [row[0] for row in rows if len(row) == 2 and row[1] in _KINDS] != list(names):
        raise GateError("an object of the history is missing")
    return {sha: names[sha] for sha, kind in rows if kind == "blob"}


def _history_paths(workspace: Workspace) -> frozenset[str]:
    """Every path that a commit in base..HEAD touches."""
    options = ("--name-only", "--no-renames", "--diff-merges=separate", "--format=")
    raw = workspace.git.run(
        workspace.history(), "log", "-z", *options, *_revisions(workspace), own=True
    )
    names = (item.strip(b"\n") for item in raw.split(b"\0"))
    return frozenset(item.decode("utf-8", "replace") for item in names if item)


def _neutral_history(workspace: Workspace) -> _NeutralHistory:
    """Put every file version under a neutral name and point HEAD at it.

    gitleaks' built-in rules skip paths (images, lock files, vendored folders) and the
    files scan skips content that starts like a binary format. Neutral names in a git
    history have neither problem, so no tracked path is ever excluded.
    """
    git, history = workspace.git, workspace.history()
    found = _introduced_blobs(workspace)
    for entry in workspace.snapshot.entries:
        found[entry.sha] = printable_path(entry.path)
    candidates = workspace.secret_candidates()
    if candidates:
        # Neutral names here too: one path per line, whatever the file is called.
        files = [(f"u{i:07d}", data) for i, (_rel, data) in enumerate(candidates)]
        folder = export_files(files, workspace.work / "neutral")
        hashed = git.run(
            history,
            "hash-object",
            "-w",
            "--no-filters",
            "--stdin-paths",
            stdin=b"".join(os.fsencode(folder / name) + b"\n" for name, _data in files),
            own=True,
        ).decode("ascii")
        for (rel, _data), sha in zip(candidates, hashed.split(), strict=True):
            found.setdefault(sha, printable_path(rel))
    paths: dict[str, str] = {}
    rows: list[str] = []
    for index, (sha, name) in enumerate(found.items()):
        neutral = f"f{index:07d}.txt"
        paths[neutral] = name
        rows.append(f"100644 blob {sha}\t{neutral}\n")
    metadata: dict[str, str | None] = {}
    texts: list[tuple[str, bytes]] = []
    for index, (rel, data) in enumerate(workspace.change_metadata()):
        if not data.strip():
            continue
        name = f"m{index:07d}.txt"
        texts.append((name, data))
        metadata[name] = rel
    if texts:
        folder = export_files(texts, workspace.work / "metadata")
        hashed = git.run(
            history,
            "hash-object",
            "-w",
            "--no-filters",
            "--stdin-paths",
            stdin=b"".join(os.fsencode(folder / name) + b"\n" for name in metadata),
            own=True,
        ).decode("ascii")
        rows.extend(
            f"100644 blob {sha}\t{name}\n"
            for name, sha in zip(metadata, hashed.split(), strict=True)
        )
    tree = git.run(history, "mktree", stdin="".join(rows).encode("ascii"), own=True)
    commit = git.run(
        history, "commit-tree", tree.decode("ascii").strip(), "-m", "files", own=True
    )
    sha = commit.decode("ascii").strip()
    git.run(history, "update-ref", "refs/heads/files", sha, own=True)
    git.run(history, "symbolic-ref", "HEAD", "refs/heads/files", own=True)
    return _NeutralHistory(paths=paths, metadata=metadata)


def _leak_findings(
    report: Path, original: Callable[[str], str | None]
) -> list[Finding]:
    """Findings of one gitleaks report; _ReportError unless it is a complete list."""
    try:
        text = report.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _ReportError from exc
    return [
        Finding(
            rule=_rule(
                "secret", _string(item.get("RuleID")), "unnamed", _GITLEAKS_RULE
            ),
            path=original(_string(item.get("File"))),
            line=_number(item.get("StartLine")),
            message="possible secret (value redacted)",
        )
        for item in _objects(_json(text))
    ]


def _is_complete(run: ToolRun, *, commits: int | None) -> bool:
    """False when the log says that something was left out of a scan."""
    for line in _COLOR.sub("", run.stderr).splitlines():
        if line.strip() and not _LOG_LINE.fullmatch(line.strip()):
            return False
        scanned = _COMMITS.fullmatch(line.strip())
        if scanned and commits is not None and int(scanned[1]) != commits:
            return False
    return True


def _secrets(workspace: Workspace, factory_root: Path) -> Outcome:
    host = workspace.host
    binary = host.find(os.environ.get("GRITHSTOW_GITLEAKS") or "gitleaks")
    if binary is None:
        return _error("gitleaks", "gitleaks is not installed: tool missing")
    if workspace.snapshot.is_tracked(Path(binary)):
        raise GateError("refusing to run gitleaks: it is a tracked file")
    version = _probe(workspace, [binary, "version"], sealed=True)
    if version is None:
        return _error("gitleaks", "gitleaks did not report a version")
    folder = factory_root / "tools" / "gates" / "gitleaks"
    config, ignore = folder / "config.toml", folder / ".gitleaksignore"
    if not config.is_file() or not ignore.is_file():
        return _error("gitleaks", "our gitleaks config or ignore file is missing")
    scratch = workspace.work / "leaks"
    scratch.mkdir()
    common = [
        "--config",
        str(config),
        "--gitleaks-ignore-path",
        str(ignore),
        "--ignore-gitleaks-allow",
        "--redact",
        "--no-banner",
        "--report-format",
        "json",
    ]
    tree, untracked, files = workspace.tree(), workspace.untracked(), workspace.files
    touched = _history_paths(workspace)

    def from_files(name: str) -> str | None:
        for root in (tree, untracked):
            for candidate in (Path(name), files / name):
                try:
                    inner = candidate.resolve().relative_to(root.resolve())
                except (ValueError, OSError):
                    continue
                return workspace.snapshot.known(inner.as_posix())
        return None

    def from_history(name: str) -> str | None:
        rel = name.replace("\\", "/")
        return printable_path(rel) if rel in touched else None

    def scan(
        name: str,
        argv: list[str],
        original: Callable[[str], str | None],
        *,
        commits: int | None = None,
    ) -> list[Finding] | Outcome:
        report = scratch / f"{name}.json"
        run = run_command(
            [binary, *argv, *common, "--report-path", str(report)],
            cwd=host.neutral,
            env=host.sealed_environment(),
            timeout=1800,
        )
        if run is None or run.returncode not in (0, 1):
            detail = _failure(run, f"gitleaks {name} scan")
            return _error("gitleaks", detail, version)
        if not _is_complete(run, commits=commits):
            detail = f"gitleaks {name} scan gave a warning: it may be incomplete"
            return _error("gitleaks", detail, version)
        try:
            findings = _leak_findings(report, original)
        except _ReportError:
            detail = f"gitleaks {name} scan left no complete report"
            return _error("gitleaks", detail, version)
        outcome = _agreed("gitleaks", version, run.returncode, findings)
        return outcome if outcome.status is GateStatus.ERROR else findings

    # 1. The files under their own names. The scanned folder holds `tree` and
    #    `untracked`, so an ignore file or a config of the tree is not at its root.
    # 2. The commits. The bare history has no files, attributes or config of the tree.
    # 3. Every file version again under a neutral name (see _neutral_history).
    history = workspace.history()
    revisions = "base..gate" if workspace.base_sha else "gate"
    found: dict[Finding, None] = {}
    log = f"{_LOG_OPTIONS} {revisions}"
    scans: list[tuple[str, list[str], Callable[[str], str | None]]] = [
        ("files", ["dir", str(files)], from_files),
        ("history", ["git", "--log-opts", log, str(history)], from_history),
    ]
    for name, argv, original in scans:
        result = scan(name, argv, original)
        if isinstance(result, Outcome):
            return result
        found.update(dict.fromkeys(result))
    neutral = _neutral_history(workspace)

    def from_neutral(name: str) -> str | None:
        if name in neutral.metadata:
            path = neutral.metadata[name]
            if path is not None:
                workspace.sensitive_paths.add(printable_path(path))
            return None
        return neutral.paths.get(name)

    result = scan(
        "content",
        ["git", "--log-opts", f"{_LOG_OPTIONS} files", str(history)],
        from_neutral,
        # All in one commit; a tree of empty files has nothing to show.
        commits=1 if any(data for _rel, data in workspace.snapshot.files()) else None,
    )
    if isinstance(result, Outcome):
        return result
    found.update(dict.fromkeys(result))
    return Outcome(
        GateStatus.FAIL if found else GateStatus.PASS,
        "gitleaks",
        version,
        list(found),
        f"{len(neutral.paths)} file versions scanned",
    )


# public entry points -------------------------------------------------------------


def run_lint(workspace: Workspace, factory_root: Path) -> GateResult:
    return _timed("lint", lambda: _lint(workspace, factory_root))


def run_types(workspace: Workspace, factory_root: Path) -> GateResult:
    return _timed("types", lambda: _types(workspace, factory_root))


def run_tests(workspace: Workspace) -> tuple[GateResult, float | None]:
    holder: list[float | None] = [None]

    def work() -> Outcome:
        outcome = _coverage_check(workspace, _tests(workspace))
        holder[0] = outcome.coverage_pct
        return outcome

    return _timed("tests", work), holder[0]


def run_secrets(workspace: Workspace, factory_root: Path) -> GateResult:
    return _timed("secrets", lambda: _secrets(workspace, factory_root))
