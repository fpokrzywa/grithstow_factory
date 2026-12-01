"""S0-8 criterion B, more spellings: directives that switch a check off also count.

test_s08_suppressions.py covers the six comments of the contract. The tools the factory
runs read more comments than those: ruff's disable, ignore and file-ignore directives,
pyright's basic mode and its per-rule switches, coverage's no-cover marker without its
colon or as one word, and the formatter's off and skip markers. A diff that adds one of
them under src/ is a finding like the others (rule "suppression.*", the file and the line),
in any usual spacing and case. Prose that only holds the same words, a pyright comment
that makes the checks stricter, and the same words in a text file that is not Python are
the controls.

Each scratch tree is gated once (module scope). Every spelling is built at run time from
parts (join), so this file holds no comment the scanners would find.
Assumptions: s08_support.py (G4: a suppression is a Finding whose rule starts with
"suppression.", whose path is the file and whose line is the line in HEAD).
"""

from __future__ import annotations

import pytest
from repo_support import Repo, git
from s01_support import commit_files, commit_green_project
from s08_support import (
    SUPPRESSIONS,
    describe,
    gate_environment,
    green_tools,
    join,
    local_report,
    result_of,
    suppression_findings,
)

from grithstow.gates.models import GateReport

HASH = join("#")

# What each directive says after the hash, in the usual case and spacing.
DIRECTIVES: dict[str, str] = {
    "ruff_disable": join("ruff", ": disable[E501]"),
    "ruff_ignore": join("ruff", ": ignore[E501]"),
    "ruff_file_ignore": join("ruff", ": file-ignore[E501]"),
    "pyright_basic": join("pyright", ": basic"),
    "pyright_rule_off": join("pyright", ": reportUnknownMemberType=false"),
    "pyright_rules_off": join(
        "pyright", ": reportUnknownMemberType=false, reportUnknownVariableType=false"
    ),
    "pragma_no_cover_bare": join("pragma", " no cover"),
    "pragma_nocover": join("pragma", ": nocover"),
    "pragma_no_cover_one_word_bare": join("pragma", " nocover"),
    "fmt_off": join("fmt", ": off"),
    "fmt_skip": join("fmt", ": skip"),
}


def spellings(text: str) -> dict[str, str]:
    """The comment in the spacings and cases people write."""
    return {
        "spaced": f"{HASH} {text}",
        "tight": f"{HASH}{text}",
        "wide": f"{HASH}   {text}",
        "no_space_after_colon": f"{HASH} {text.replace(': ', ':', 1)}",
        "upper": f"{HASH} {text.upper()}",
        "title": f"{HASH} {text.title()}",
    }


def added_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for key, text in DIRECTIVES.items():
        for variant, comment in spellings(text).items():
            files[f"src/sup_{key}_{variant}.py"] = f"A = 1\nB = 2\nC = 3  {comment}\n"
        files[f"src/sup_{key}_own_line.py"] = f"A = 1\nB = 2\n{HASH} {text}\nC = 3\n"
    return files


PROSE = (
    '"""Notes on the build.\n\n'
    "The words fmt: off, fmt: skip, pragma no cover, pragma: nocover, ruff: disable,\n"
    "ruff: ignore, ruff: file-ignore and pyright: basic only describe switches here.\n"
    '"""\n\n'
    f'WORDS = "{DIRECTIVES["fmt_off"]} {DIRECTIVES["pragma_no_cover_bare"]}"\n'
)
STRICT = f"A = 1\nB = 2\nC = 3  {HASH} " + join("pyright", ": strict") + "\n"
STRICT_OWN_LINE = f"{HASH} " + join("pyright", ": strict") + "\nA = 1\n"
NOTES_WITH_NOQA = f"Notes\n\nline\n{SUPPRESSIONS['noqa']}\n"
NOTES_WITH_NEW = "Notes\n\nline\n" + f"{HASH} {DIRECTIVES['fmt_off']}\n"
NOTES_PROSE = "Notes\n\nline\n" + " ".join(DIRECTIVES.values()) + "\n"


@pytest.fixture(scope="module")
def spelling_report(tmp_path_factory: pytest.TempPathFactory) -> GateReport:
    path = tmp_path_factory.mktemp("spellings")
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    commit_green_project(repo)
    base = repo.head()
    files = added_files()
    files["src/prose.py"] = PROSE
    files["src/strict.py"] = STRICT
    files["src/strict_own_line.py"] = STRICT_OWN_LINE
    files["docs/notes_noqa.txt"] = NOTES_WITH_NOQA
    files["docs/notes_new.txt"] = NOTES_WITH_NEW
    files["docs/notes_prose.txt"] = NOTES_PROSE
    commit_files(repo, files)
    src_files = [name for name in files if name.startswith("src/")]
    tools = green_tools(
        tmp_path_factory.mktemp("spelling-tools"), [*src_files, "src/app.py"]
    )
    with gate_environment(tools):
        return local_report(repo.path, base)


def lines_found(report: GateReport, path: str) -> list[int | None]:
    return [
        found.line for _, found in suppression_findings(report) if found.path == path
    ]


CASES: list[tuple[str, int, str]] = [
    (f"src/sup_{key}_{variant}.py", 3, f"{key}-{variant}")
    for key in DIRECTIVES
    for variant in (*spellings(""), "own_line")
]


@pytest.mark.parametrize(
    ("path", "line"), [pytest.param(p, n, id=i) for p, n, i in CASES]
)
def test_a_directive_that_switches_a_check_off_is_a_finding_at_its_line(
    spelling_report: GateReport, path: str, line: int
) -> None:
    assert line in lines_found(spelling_report, path), describe(spelling_report)
    hits = [
        gate
        for gate, found in suppression_findings(spelling_report)
        if found.path == path and found.line == line
    ]
    for gate in hits:
        assert not result_of(spelling_report, gate).is_green
    assert spelling_report.passed is False


def test_the_existing_noqa_comment_in_a_text_file_is_a_finding(
    spelling_report: GateReport,
) -> None:
    assert lines_found(spelling_report, "docs/notes_noqa.txt") == [4]


def test_a_new_spelling_in_a_text_file_is_a_finding_like_the_existing_one(
    spelling_report: GateReport,
) -> None:
    assert lines_found(spelling_report, "docs/notes_new.txt") == [4], describe(
        spelling_report
    )


@pytest.mark.parametrize(
    "path",
    ["src/prose.py", "src/strict.py", "src/strict_own_line.py", "docs/notes_prose.txt"],
)
def test_prose_and_a_stricter_pyright_comment_are_not_findings(
    spelling_report: GateReport, path: str
) -> None:
    assert lines_found(spelling_report, path) == [], describe(spelling_report)
