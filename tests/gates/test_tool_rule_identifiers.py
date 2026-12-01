"""S0-1b T7: a rule identifier from a tool is kept only when it has that tool's known form.

The report prints the rule of each finding and the CLI prints the blocked reasons, so a
rule field is printed text. ruff, pyright and gitleaks name their rules in JSON; a value
that is not a rule of that tool (a credential-shaped string a malformed diagnostic carries,
for example) must become the gate's fixed fallback, and must appear nowhere in the report.
A known rule (F401, reportMissingImports, aws-access-token) is kept. pytest prints no rule
name: its findings are fixed rules, and a test id that carries secret-shaped text stays
out of the report.

The credential-shaped values are built at run time and never written out in this file.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from repo_support import (
    REPO_ROOT,
    GateRun,
    Repo,
    gate_findings,
    gate_result,
    git,
    scrubbed_env,
)
from s01_support import (
    FakeTools,
    commit_files,
    make_fake_tools,
    pyright_report,
)

from grithstow.gates.checkout import Git, Workspace, take_snapshot
from grithstow.gates.environment import Host
from grithstow.gates.models import GateResult, GateStatus
from grithstow.gates.tools import run_lint


def credential_shaped() -> list[str]:
    """Strings a tool might print in a rule field, built here so no literal secret exists."""
    github = "".join(["gh", "p", "_", "Z" * 36])
    upper = "".join(["AK", "IA", "Q" * 16])
    return [github, upper]


SECRETS = credential_shaped()


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    return make_fake_tools(tmp_path)


def base_repo(new_repo: Callable[[str], Repo], name: str) -> Repo:
    repo = new_repo(name)
    commit_files(
        repo,
        {
            "src/app.py": "VALUE = 1\n",
            "tests/test_app.py": "def test_app() -> None:\n    assert True\n",
            "notes.txt": "plain notes\n",
        },
    )
    return repo


def printed_rules(result: GateRun, gate: str) -> list[str]:
    assert result.report is not None, result.output
    return [str(item["rule"]) for item in gate_findings(result.report, gate)]


def report_text(result: GateRun) -> str:
    return json.dumps(result.report, sort_keys=True) + result.output


def ruff_finding(code: str) -> list[dict[str, Any]]:
    return [
        {
            "code": code,
            "filename": "src/app.py",
            "location": {"row": 1, "column": 1},
            "message": "a finding",
        }
    ]


def pyright_finding(rule: str) -> str:
    diagnostic = {
        "severity": "error",
        "rule": rule,
        "file": "src/app.py",
        "message": "a diagnostic",
        "range": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 0, "character": 1},
        },
    }
    return pyright_report([diagnostic], errors=1, files=1)


@pytest.mark.parametrize("secret", SECRETS, ids=["github-shaped", "aws-shaped"])
def test_ruff_code_that_is_not_a_ruff_code_becomes_the_fallback(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    secret: str,
) -> None:
    # Hole today: any identifier-shaped code is copied into the finding as it is.
    repo = base_repo(new_repo, f"ruff-secret-{len(secret)}")
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec(
        "ruff", "check", exit_code=1, stdout=json.dumps(ruff_finding(secret))
    )
    fake_tools.set_spec("ruff", "format", exit_code=0, stdout="")

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "lint")) == {"lint.syntax"}, result.output
    assert secret not in report_text(result)


@pytest.mark.parametrize("secret", SECRETS, ids=["github-shaped", "aws-shaped"])
def test_pyright_rule_that_is_not_a_pyright_rule_becomes_the_fallback(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    secret: str,
) -> None:
    # Hole today: the pyright rule name is copied without a format check.
    repo = base_repo(new_repo, f"pyright-secret-{len(secret)}")
    fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    fake_tools.set_spec("pyright", "run", exit_code=1, stdout=pyright_finding(secret))

    result = run_gates(repo.path, only=["types"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "types")) == {"types.error"}, result.output
    assert secret not in report_text(result)


@pytest.mark.parametrize("secret", SECRETS, ids=["github-shaped", "aws-shaped"])
def test_gitleaks_rule_that_is_not_a_gitleaks_rule_becomes_the_fallback(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    secret: str,
) -> None:
    # Hole today: the RuleID is copied as it is into the finding and the blocked reasons.
    repo = base_repo(new_repo, f"gitleaks-secret-{len(secret)}")
    report = json.dumps([{"RuleID": secret, "File": "notes.txt", "StartLine": 1}])
    fake_tools.set_gitleaks_custom(report, exit_code=1)

    result = run_gates(repo.path, only=["secrets"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "secrets")) == {"secret.unnamed"}, result.output
    assert secret not in report_text(result)


def test_pytest_failure_line_with_secret_shaped_text_never_reaches_the_report(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    # pytest names no rule; its findings carry fixed rules. The test id that follows
    # FAILED is printed text too, and only the file of it is kept. Control for the
    # fixed rule and for the text staying out of the report.
    secret = SECRETS[0]
    repo = base_repo(new_repo, "pytest-secret")
    fake_tools.set_spec("pytest", "--version", stdout="pytest 9.2.0\n")
    fake_tools.set_spec(
        "pytest",
        "run",
        exit_code=1,
        stdout=f"FAILED tests/test_app.py::test_app - {secret}\n1 failed in 0.1s\n",
    )

    result = run_gates(repo.path, only=["tests"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "tests")) == {"tests.failed"}, result.output
    assert secret not in report_text(result)


@pytest.mark.parametrize(
    ("tool", "gate", "rule", "expected"),
    [
        ("ruff", "lint", "F401", "lint.F401"),
        ("pyright", "types", "reportMissingImports", "types.reportMissingImports"),
        ("gitleaks", "secrets", "aws-access-token", "secret.aws-access-token"),
    ],
    ids=["ruff-known-code", "pyright-known-rule", "gitleaks-known-rule"],
)
def test_a_known_rule_identifier_is_kept(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    tool: str,
    gate: str,
    rule: str,
    expected: str,
) -> None:
    # Control: a rule in the tool's own form is printed as the tool named it.
    repo = base_repo(new_repo, f"known-{tool}")
    if tool == "ruff":
        fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
        fake_tools.set_spec(
            "ruff", "check", exit_code=1, stdout=json.dumps(ruff_finding(rule))
        )
        fake_tools.set_spec("ruff", "format", exit_code=0, stdout="")
    elif tool == "pyright":
        fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
        fake_tools.set_spec("pyright", "run", exit_code=1, stdout=pyright_finding(rule))
    else:
        report = json.dumps([{"RuleID": rule, "File": "notes.txt", "StartLine": 1}])
        fake_tools.set_gitleaks_custom(report, exit_code=1)

    result = run_gates(repo.path, only=[gate], extra_env=fake_tools.env())

    assert set(printed_rules(result, gate)) == {expected}, result.output
    assert gate_result(result.report or {}, gate)["status"] == "fail", result.output


# --- S0-1b U8: gitleaks rule names must have the tool's form, and ruff codes the strict form
# An unknown lower-case word or a hyphenated passphrase has the shape of a gitleaks rule
# name, but no release names it: it becomes secret.unnamed and appears nowhere. The known
# ids of gitleaks 8.30.1 (and the fixed fallback) are kept as named. The words are built
# here at run time.
def unknown_gitleaks_words() -> list[str]:
    return [
        "zzunlisted",
        "-".join(["correct", "horse", "battery", "staple"]),
    ]


@pytest.mark.parametrize(
    "word",
    unknown_gitleaks_words(),
    ids=["plain-word", "hyphenated-passphrase"],
)
def test_gitleaks_rule_that_is_an_unknown_word_becomes_the_fallback(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    word: str,
) -> None:
    # Hole today: a lower-case word or a hyphenated passphrase matches the rule-name form.
    repo = base_repo(new_repo, f"gitleaks-word-{len(word)}")
    report = json.dumps([{"RuleID": word, "File": "notes.txt", "StartLine": 1}])
    fake_tools.set_gitleaks_custom(report, exit_code=1)

    result = run_gates(repo.path, only=["secrets"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "secrets")) == {"secret.unnamed"}, result.output
    assert word not in report_text(result)


@pytest.mark.parametrize(
    "rule",
    ["github-pat", "private-key", "1password-secret-key"],
    ids=["github-pat", "private-key", "1password-secret-key"],
)
def test_a_known_gitleaks_rule_identifier_is_kept_as_named(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    rule: str,
) -> None:
    # Control: ids that gitleaks names are printed as the tool named them.
    repo = base_repo(new_repo, f"gitleaks-known-{len(rule)}")
    report = json.dumps([{"RuleID": rule, "File": "notes.txt", "StartLine": 1}])
    fake_tools.set_gitleaks_custom(report, exit_code=1)

    result = run_gates(repo.path, only=["secrets"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "secrets")) == {f"secret.{rule}"}, result.output


@pytest.mark.parametrize(
    "code", ["ABCDE1", "AB12345"], ids=["five-letters", "five-digits"]
)
def test_ruff_code_over_the_strict_format_becomes_the_fallback(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    code: str,
) -> None:
    # Hole today: the form allows up to five letters. The strict form is at most four
    # letters and four digits; a code over it is not a ruff rule and becomes lint.syntax.
    repo = base_repo(new_repo, f"ruff-over-{len(code)}")
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec(
        "ruff", "check", exit_code=1, stdout=json.dumps(ruff_finding(code))
    )
    fake_tools.set_spec("ruff", "format", exit_code=0, stdout="")

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "lint")) == {"lint.syntax"}, result.output
    assert code not in report_text(result)


@pytest.mark.parametrize(
    "code", ["PLR0913", "UP006"], ids=["three-letters", "two-letters"]
)
def test_control_a_ruff_code_in_the_strict_format_is_kept(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    code: str,
) -> None:
    # Control: a ruff code of letters then digits, within four and four, is printed as is.
    repo = base_repo(new_repo, f"ruff-kept-{code}")
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec(
        "ruff", "check", exit_code=1, stdout=json.dumps(ruff_finding(code))
    )
    fake_tools.set_spec("ruff", "format", exit_code=0, stdout="")

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "lint")) == {f"lint.{code}"}, result.output


# --- S0-1b V7: a ruff code is kept only when the pinned ruff lists it --------------------
# The strict letters-and-digits form is no proof that a code exists: ZZZ999 and PLR9999
# have it and are not rules. The pinned ruff lists its rules offline, as
# `python -m ruff rule --all --output-format json` (a JSON list of objects with a "code"),
# and only a code on that list is printed as named; any other becomes lint.syntax and
# appears nowhere in the report. A catalog that cannot be read (a failing command, no
# output, text that is not JSON, JSON of another shape, no rule at all) is an ERROR: the
# gate cannot tell which codes are real. The fake ruff answers the catalog as the spec
# key "rule"; where a test sets none, the real ruff of the test interpreter answers.
KNOWN_FAKE_CODES = ("F401", "PLR0913", "UP006", "ASYNC100")


def fake_catalog(codes: Sequence[str]) -> str:
    """`ruff rule --all --output-format json` for a ruff that has exactly these rules."""
    return json.dumps(
        [
            {
                "name": f"rule-{number}",
                "code": code,
                "linter": "Fake",
                "summary": "a rule",
                "explanation": "text",
                "fix": "Fix is not available.",
                "fix_availability": "None",
                "preview": False,
            }
            for number, code in enumerate(codes)
        ]
    )


def ruff_findings(codes: Sequence[str]) -> list[dict[str, Any]]:
    """One finding per code, each on its own line so that none is a duplicate."""
    return [
        {
            "code": code,
            "filename": "src/app.py",
            "location": {"row": row, "column": 1},
            "message": "a finding",
        }
        for row, code in enumerate(codes, start=1)
    ]


def set_ruff(
    fake_tools: FakeTools, codes: Sequence[str], catalog: str | None = None
) -> None:
    """`ruff check` reports `codes`; the catalog is `catalog` (None: the real ruff's)."""
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec(
        "ruff", "check", exit_code=1, stdout=json.dumps(ruff_findings(codes))
    )
    fake_tools.set_spec("ruff", "format", exit_code=0, stdout="")
    if catalog is not None:
        fake_tools.set_spec("ruff", "rule", exit_code=0, stdout=catalog)


def credential_like_codes() -> list[str]:
    """Codes with the strict ruff form (letters then digits) that look like key ids."""
    return [
        "".join(["AK", "IA", "1234"]),
        "".join(["GH", "P", "0123"]),
        "".join(["XO", "XB", "9999"]),
    ]


UNKNOWN_CODES = [
    "ZZZ999",
    "PLR9999",
    "F999",
    "E9999",
    "RUF999",
    "UP999",
    "SIM999",
    "ASYNC999",
    "T999",
    "AB123",
    *credential_like_codes(),
]
MALFORMED_CODES = ["F999X", "f401", " F401", "F401 ", "F-401", "F 401", "401", "F"]


@pytest.mark.parametrize("code", UNKNOWN_CODES)
def test_a_ruff_code_the_catalog_lacks_becomes_the_fallback(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    code: str,
) -> None:
    # Hole today: any code in the strict form is copied into the finding as it is.
    repo = base_repo(new_repo, f"ruff-unknown-{len(code)}")
    set_ruff(fake_tools, [code], fake_catalog(KNOWN_FAKE_CODES))

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "lint")) == {"lint.syntax"}, result.output
    assert code not in report_text(result)


@pytest.mark.parametrize("code", MALFORMED_CODES)
def test_a_malformed_ruff_code_becomes_the_fallback_even_when_the_catalog_has_it(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    code: str,
) -> None:
    # Control: a code is compared exactly; near misses of a listed code are not listed.
    repo = base_repo(new_repo, f"ruff-malformed-{len(code)}")
    set_ruff(fake_tools, [code], fake_catalog(KNOWN_FAKE_CODES))

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert set(printed_rules(result, "lint")) == {"lint.syntax"}, result.output
    assert f"lint.{code}" not in report_text(result)


def test_every_code_of_the_catalog_is_kept_and_nothing_else(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    # Control: a catalog of four codes keeps those four as named, in one report that
    # also holds an unknown code of the same form.
    repo = base_repo(new_repo, "ruff-catalog-kept")
    codes = [*KNOWN_FAKE_CODES, "ZZZ999"]
    set_ruff(fake_tools, codes, fake_catalog(KNOWN_FAKE_CODES))

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    expected = {f"lint.{code}" for code in KNOWN_FAKE_CODES} | {"lint.syntax"}
    assert set(printed_rules(result, "lint")) == expected, result.output
    assert "ZZZ999" not in report_text(result)


def real_catalog_codes() -> list[str]:
    """The codes of the test interpreter's own ruff, as the gate would read them."""
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "rule", "--all", "--output-format", "json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=scrubbed_env(),
        timeout=300,
        check=True,
    )
    data = cast("list[dict[str, Any]]", json.loads(proc.stdout))
    return sorted({str(item["code"]) for item in data})


def test_codes_of_the_real_pinned_ruff_catalog_are_kept_and_unknown_ones_are_not(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
) -> None:
    # Control (the unknown half is the hole today): the catalog is the real one, reached
    # through the fake python's pass-through. Every fiftieth real code, the first and the
    # last, are kept; ZZZ999 and PLR9999 are not.
    real = real_catalog_codes()
    sample = [*real[::50], real[-1]]
    unknown = [code for code in ("ZZZ999", "PLR9999") if code not in real]
    assert unknown == ["ZZZ999", "PLR9999"], "the sample of unknown codes is real"
    repo = base_repo(new_repo, "ruff-catalog-real")
    set_ruff(fake_tools, [*sample, *unknown])

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    expected = {f"lint.{code}" for code in sample} | {"lint.syntax"}
    assert set(printed_rules(result, "lint")) == expected, result.output
    for code in unknown:
        assert code not in report_text(result)


BAD_CATALOGS: tuple[tuple[str, int, str], ...] = (
    ("command-fails", 2, ""),
    ("command-fails-with-a-valid-list", 1, fake_catalog(KNOWN_FAKE_CODES)),
    ("no-output", 0, ""),
    ("only-whitespace", 0, "\n  \n"),
    ("not-json", 0, "ruff: error"),
    ("truncated-json", 0, fake_catalog(KNOWN_FAKE_CODES)[:60]),
    ("object-not-list", 0, '{"code": "F401"}'),
    ("list-of-numbers", 0, "[1, 2, 3]"),
    ("list-of-strings", 0, '["F401", "UP006"]'),
    ("objects-without-code", 0, '[{"name": "unused-import"}]'),
    ("code-not-a-string", 0, '[{"code": 401}]'),
    ("empty-code", 0, '[{"code": ""}]'),
    ("empty-list", 0, "[]"),
    ("null", 0, "null"),
)


@pytest.mark.parametrize(
    ("case", "exit_code", "text"),
    BAD_CATALOGS,
    ids=[case for case, _, _ in BAD_CATALOGS],
)
def test_an_unreadable_ruff_catalog_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    case: str,
    exit_code: int,
    text: str,
) -> None:
    # Hole today: the catalog is never read, so a gate that cannot tell real codes from
    # invented ones still reports a finding (fail) and keeps the code it was given.
    repo = base_repo(new_repo, f"ruff-bad-catalog-{case}")
    set_ruff(fake_tools, ["F401"])
    fake_tools.set_spec("ruff", "rule", exit_code=exit_code, stdout=text)

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "lint")["status"] == "error", (
        f"{case}: {result.output}"
    )
    assert result.returncode != 0, result.output


# --- S0-1b W5: a catalog code has the form of a ruff code, or the catalog is unreadable ---
# The pinned ruff lists its rules (`ruff rule --all --output-format json`); the gate
# trusts that list to say which codes a diagnostic may name. A catalog code that is not
# capital letters followed by digits is not something ruff lists, so the catalog is not
# the one the gate can trust: the lint gate is ERROR, and neither the string nor a
# finding carrying it reaches the result. This holds when no diagnostic names the string
# and when one does. A null code (a rule that has none yet) is skipped, and every code of
# the real pinned list is still accepted. Most cases run in process (run_lint on a real
# checkout, with the fake python), a few through run_all.sh.
def odd_codes() -> list[tuple[str, str, bool]]:
    """(case, the catalog code, whether the text is distinctive enough to look for)."""
    devanagari = chr(0x096A) + chr(0x0966) + chr(0x0967)  # Devanagari digits 401
    return [
        ("lower-case", "f401", True),
        ("leading-space", " F401", True),
        ("trailing-space", "F401 ", True),
        ("inner-space", "F 401", True),
        ("hyphen", "F-401", True),
        ("trailing-punctuation", "F401!", True),
        ("trailing-newline", "F401\n", True),
        ("inner-newline", "F\n401", True),
        ("nul-byte", "F401\x00", True),
        ("non-ascii-digits", "F" + devanagari, True),
        ("fullwidth-digits", "F" + chr(0xFF14) + chr(0xFF10) + chr(0xFF11), True),
        ("non-ascii-letter", chr(0x00C4) + "401", True),
        ("digits-only", "401", False),
        ("letters-only", "ABCD", True),
        ("single-letter", "F", False),
        ("very-long-digits", "F" + "1" * 10_000, True),
        ("very-long-letters", "A" * 10_000 + "1", True),
        ("github-shaped", SECRETS[0], True),
        ("aws-shaped-letters-only", SECRETS[1], True),
    ]


ODD_CODES = odd_codes()
CATALOG_ONLY = ("lower-case", "github-shaped")


@pytest.fixture(scope="module")
def lint_workspace(tmp_path_factory: pytest.TempPathFactory) -> Workspace:
    """A real checkout (one commit) and a workspace over it, built once per module."""
    base = tmp_path_factory.mktemp("w5-in-process")
    path = base / "checkout"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})
    work = base / "work"
    work.mkdir()
    host = Host(path, work, REPO_ROOT)
    tool = Git(host)
    snapshot = take_snapshot(tool, path, tool.commit(path, "HEAD"), work)
    return Workspace(host, tool, snapshot, "", work)


def run_lint_in_process(
    workspace: Workspace, fake_tools: FakeTools, monkeypatch: pytest.MonkeyPatch
) -> GateResult:
    monkeypatch.setenv("GRITHSTOW_PYTHON", str(fake_tools.python))
    return run_lint(workspace, REPO_ROOT)


def everything_printed(result: GateResult) -> str:
    """The result as the report prints it, escaped and unescaped."""
    data = dataclasses.asdict(result)
    return "\n".join(
        [
            repr(result),
            json.dumps(data),
            json.dumps(data, ensure_ascii=False),
            *(item.rule + item.message + str(item.path) for item in result.findings),
        ]
    )


def forms_of(text: str) -> list[str]:
    """The text as it may appear in output: as it is, JSON-escaped, repr-escaped."""
    return [
        form
        for form in {
            text,
            json.dumps(text)[1:-1],
            json.dumps(text, ensure_ascii=False)[1:-1],
            repr(text)[1:-1],
        }
        if form
    ]


@pytest.mark.parametrize(
    ("case", "code", "distinctive"), ODD_CODES, ids=[case for case, _, _ in ODD_CODES]
)
def test_a_catalog_code_that_is_not_a_ruff_code_makes_the_lint_gate_an_error(
    lint_workspace: Workspace,
    fake_tools: FakeTools,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    code: str,
    distinctive: bool,
) -> None:
    # Hole today: any non-empty string of the catalog is trusted, so a diagnostic naming
    # the same string passes the check and the string is printed as the finding's rule.
    set_ruff(fake_tools, ["F401", code], fake_catalog(["F401", code]))

    result = run_lint_in_process(lint_workspace, fake_tools, monkeypatch)

    assert result.status is GateStatus.ERROR, f"{case}: {result.status} {result.detail}"
    if distinctive:
        printed = everything_printed(result)
        for form in forms_of(code):
            assert form not in printed, f"{case}: the string reached the result"


@pytest.mark.parametrize("case", CATALOG_ONLY)
def test_a_bad_catalog_code_is_an_error_even_when_no_diagnostic_names_it(
    lint_workspace: Workspace,
    fake_tools: FakeTools,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # Hole today: the catalog is read only for membership, so a bad code nobody names is
    # never noticed and the gate reports the ordinary finding.
    code = next(item for name, item, _ in ODD_CODES if name == case)
    set_ruff(fake_tools, ["F401"], fake_catalog(["F401", code]))

    result = run_lint_in_process(lint_workspace, fake_tools, monkeypatch)

    assert result.status is GateStatus.ERROR, f"{case}: {result.status} {result.detail}"
    printed = everything_printed(result)
    for form in forms_of(code):
        assert form not in printed, f"{case}: the string reached the result"


@pytest.mark.parametrize("secret", SECRETS[:1], ids=["github-shaped"])
def test_a_credential_shaped_catalog_code_is_an_error_and_never_printed(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    secret: str,
) -> None:
    # The same through run_all.sh: the catalog and a diagnostic both hold the string.
    repo = base_repo(new_repo, f"ruff-catalog-secret-{len(secret)}")
    set_ruff(fake_tools, ["F401", secret], fake_catalog(["F401", secret]))

    result = run_gates(repo.path, only=["lint"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "lint")["status"] == "error", result.output
    assert result.returncode != 0, result.output
    assert secret not in report_text(result)


def test_null_codes_in_the_catalog_are_skipped(
    lint_workspace: Workspace,
    fake_tools: FakeTools,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Control: a rule that has no code yet is listed with null; it is neither a code nor
    # a reason to distrust the list, and the listed codes are kept as named.
    catalog = cast("list[dict[str, Any]]", json.loads(fake_catalog(["F401", "UP006"])))
    catalog.insert(1, {**catalog[0], "name": "no-code-yet", "code": None})
    catalog.append({**catalog[0], "name": "another-no-code", "code": None})
    set_ruff(fake_tools, ["F401", "UP006", "ZZZ999"], json.dumps(catalog))

    result = run_lint_in_process(lint_workspace, fake_tools, monkeypatch)

    assert result.status is GateStatus.FAIL, f"{result.status} {result.detail}"
    assert {item.rule for item in result.findings} == {
        "lint.F401",
        "lint.UP006",
        "lint.syntax",
    }
    assert "ZZZ999" not in everything_printed(result)


def test_every_non_null_code_of_the_real_pinned_catalog_is_accepted(
    lint_workspace: Workspace,
    fake_tools: FakeTools,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Control (the over-correction guard): the pinned ruff lists 977 rules, 973 of them
    # with a code; each of those codes is capital letters then digits, and each, named by
    # a diagnostic, is printed as named. The catalog is the real one (no spec for "rule",
    # so the fake python hands the call to the real ruff), and null codes are skipped.
    listed = cast("list[dict[str, Any]]", json.loads(real_catalog_text()))
    codes = sorted({str(item["code"]) for item in listed if item["code"] is not None})
    assert len(codes) > 900, "the real catalog was not read"
    assert all(re.fullmatch(r"[A-Z]+[0-9]+", code) for code in codes), "premise"
    set_ruff(fake_tools, codes)

    result = run_lint_in_process(lint_workspace, fake_tools, monkeypatch)

    assert result.status is GateStatus.FAIL, f"{result.status} {result.detail}"
    assert {item.rule for item in result.findings} == {f"lint.{code}" for code in codes}


def real_catalog_text() -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "rule", "--all", "--output-format", "json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=scrubbed_env(),
        timeout=300,
        check=True,
    )
    return proc.stdout
