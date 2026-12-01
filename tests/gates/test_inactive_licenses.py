"""S0-1 B2: an uninstalled locked package passes only with a marker and a reviewed override.

A locked package that is not installed passes only when its uv.lock marker excludes the
running platform AND config/licenses.yaml has an override with the same name, version
and an allowed license. Otherwise it is license.not_installed. The override must never
bypass the marker or the installed-metadata check.
"""

from __future__ import annotations

import itertools
import platform
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from packaging.markers import (
    InvalidMarker,
    Marker,
    UndefinedComparison,
    UndefinedEnvironmentName,
)
from packaging.specifiers import InvalidSpecifier, Specifier
from packaging.version import InvalidVersion, Version
from repo_support import DENYLIST_PATH, GateRun, Repo, gate_findings, gate_result
from s01_support import (
    commit_files,
    license_result,
    other_platform,
    pin_lock,
    pyproject_text,
    reviewed_override,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.markers import evaluate_marker
from grithstow.gates.models import GateStatus

PACKAGE = "zz-inactive-demo"


def active_marker() -> str:
    return f"sys_platform == '{sys.platform}'"


def excluded_marker() -> str:
    return f"sys_platform == '{other_platform()}'"


def inactive_files(marker: str | None) -> dict[str, str]:
    """A project that depends on PACKAGE==1.0, optionally only where `marker` holds."""
    requirement = f"{PACKAGE}==1.0"
    edge = ""
    if marker is not None:
        requirement = f"{requirement}; {marker}"
        edge = f', marker = "{marker}"'
    lock = (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        "dependencies = [\n"
        f'    {{ name = "{PACKAGE}"{edge} }},\n'
        "]\n\n"
        "[package.metadata]\n"
        f'requires-dist = [{{ name = "{PACKAGE}", specifier = "==1.0"{edge} }}]\n\n'
        "[[package]]\n"
        f'name = "{PACKAGE}"\n'
        'version = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    return {"pyproject.toml": pyproject_text([requirement]), "uv.lock": pin_lock(lock)}


def factory_with_override(root: Path) -> Path:
    """A factory root whose config/licenses.yaml reviews PACKAGE 1.0 as MIT."""
    (root / "config").mkdir(parents=True)
    shutil.copyfile(DENYLIST_PATH, root / "config" / "denylist.yaml")
    licenses = ("allowed:\n  - MIT\noverrides:\n") + reviewed_override(PACKAGE, "1.0")
    (root / "config" / "licenses.yaml").write_text(licenses, encoding="utf-8")
    return root


def test_override_does_not_excuse_an_active_uninstalled_package(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("active-override")
    commit_files(repo, inactive_files(active_marker()))
    factory = factory_with_override(tmp_path / "factory")

    result = run_licenses(repo.path, factory)

    assert result.status is GateStatus.FAIL, result
    assert "license.not_installed" in [item.rule for item in result.findings], result


def test_override_does_not_excuse_an_unconditional_uninstalled_package(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("unconditional-override")
    commit_files(repo, inactive_files(None))
    factory = factory_with_override(tmp_path / "factory")

    result = run_licenses(repo.path, factory)

    assert result.status is GateStatus.FAIL, result
    assert "license.not_installed" in [item.rule for item in result.findings], result


def test_excluded_marker_with_reviewed_override_passes(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("excluded-override")
    commit_files(repo, inactive_files(excluded_marker()))
    factory = factory_with_override(tmp_path / "factory")

    result = run_licenses(repo.path, factory)

    assert result.status is GateStatus.PASS, result
    assert result.findings == ()


def test_excluded_marker_without_override_still_fails_not_installed(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    repo = new_repo("excluded-no-override")
    commit_files(repo, inactive_files(excluded_marker()))

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "fail", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert rules == ["license.not_installed"], rules


def test_active_uninstalled_package_without_override_fails_not_installed(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    repo = new_repo("active-no-override")
    commit_files(repo, inactive_files(active_marker()))

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "fail", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert rules == ["license.not_installed"], rules


# --- S0-1b W1: every marker the standard can answer is answered, and only those --------
# evaluate_marker(text, env) is True, False or None ("cannot tell"). The whole text must
# be a marker packaging parses; each comparison of a variable the environment holds is
# judged the way packaging.markers.Marker judges it (version variables with every PEP 440
# operator; other variables with ==, !=, in and not in, never an ordering); and/or and
# parentheses are three-valued (False and None is False, True or None is True, else
# None). A variable the environment lacks (`extra` without a value, platform_release
# here) is None. in/not in on a version variable is certain only when whole-item
# membership ("3.12" in "3.11 3.12") and the substring test packaging runs agree.
# The expected values are packaging's own, asked of Marker, never this module's output.
Tri = bool | None
ENVIRONMENTS: dict[str, dict[str, str]] = {
    "linux": {
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "python_version": "3.12",
        "python_full_version": "3.12.1",
    },
    "windows": {
        "sys_platform": "win32",
        "os_name": "nt",
        "platform_system": "Windows",
        "platform_machine": "AMD64",
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "python_version": "3.11",
        "python_full_version": "3.11.9",
    },
    "mac-pypy": {
        "sys_platform": "darwin",
        "os_name": "posix",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
        "platform_python_implementation": "PyPy",
        "implementation_name": "pypy",
        "python_version": "3.10",
        "python_full_version": "3.10.14",
    },
}
LINUX = ENVIRONMENTS["linux"]
STRING_VARIABLES = (
    "sys_platform",
    "os_name",
    "platform_system",
    "platform_machine",
    "platform_python_implementation",
    "implementation_name",
)
VERSION_VARIABLES = ("python_version", "python_full_version")
STRING_LITERALS = (
    "win32",
    "linux",
    "darwin",
    "win32 linux",
    "nt",
    "posix",
    "nt posix",
    "Linux",
    "Windows",
    "Darwin",
    "x86_64",
    "AMD64",
    "arm64",
    "CPython",
    "PyPy",
    "cpython",
    "pypy",
    "",
    "l",
    "inux",
    "wi",
)
VERSION_LITERALS = (
    "3",
    "3.1",
    "3.10",
    "3.11",
    "3.12",
    "3.13",
    "3.123",
    "3.12.0",
    "3.12.1",
    "3.12.13",
    "3.11.9",
    "3.10.14",
    "3.12.1.0",
    "3.12.1rc1",
    "3.12.1+local",
    "2.7",
    "3.*",
    "3.1.*",
    "3.12.*",
    "3.11.*",
    "3.12.1.*",
    "3.11 3.12",
    "3.12 3.13",
    "3.10 3.11",
    "abc",
    "",
)
PEP_440_OPERATORS = ("==", "!=", "<", "<=", ">", ">=", "~=", "===")
BOTH_ORDERS = (False, True)


def marker_text(
    variable: str, operator: str, literal: str, *, literal_first: bool
) -> str:
    if literal_first:
        return f"'{literal}' {operator} {variable}"
    return f"{variable} {operator} '{literal}'"


def packaging_says(text: str, env: dict[str, str]) -> Tri:
    """packaging's answer; None when packaging itself cannot give one (an error)."""
    try:
        return Marker(text).evaluate(dict(env))
    except (
        InvalidMarker,
        UndefinedComparison,
        UndefinedEnvironmentName,
        ValueError,
        RecursionError,
    ):
        return None


def packaging_parses(text: str) -> bool:
    try:
        Marker(text)
    except (InvalidMarker, ValueError, RecursionError):
        return False
    return True


def is_specifier(text: str) -> bool:
    try:
        Specifier(text)
    except (InvalidSpecifier, ValueError):
        return False
    return True


def is_version(text: str) -> bool:
    try:
        Version(text)
    except (InvalidVersion, ValueError):
        return False
    return True


# uv reads only the release of a version in a marker, packaging reads all of it, so a
# pre-release, post-release, dev or local part can make the two disagree, and a certain
# False would drop a package from the license check on packaging's word alone. A
# comparison of a version variable with a literal is therefore certain only when every
# reading agrees: the interpreter's value as written and release-only, against the
# literal as written and release-only (Version(...).release), each combination judged by
# packaging; the answer is packaging's when all combinations give the same one and
# packaging can evaluate each, else None. A plain release (3.12, 3.12.1) has one reading;
# a trailing .* after == and != is read as written. An epoch is None. A leading v, outer
# blanks, a non-canonical spelling or a number over 9 digits, `===` (not a marker
# operator for uv) and a literal-first `~=` need only to be sound (None or packaging's).
# A clause that is no valid PEP 440 specifier (a local label after < <= > >=) is None.
PLAIN_RELEASE = re.compile(r"[0-9]+(?:\.[0-9]+)*")
BIG_NUMBER = re.compile(r"[0-9]{10,}")
VERSION_ENVIRONMENTS: dict[str, dict[str, str]] = {
    **ENVIRONMENTS,
    "release-candidate": {
        **LINUX,
        "python_version": "3.14",
        "python_full_version": "3.14.0rc1",
    },
    "trailing-plus": {**LINUX, "python_full_version": "3.12.1+"},
}


def release_of(text: str) -> str | None:
    try:
        return ".".join(str(part) for part in Version(text).release)
    except (InvalidVersion, ValueError):
        found = re.match(r"[0-9]+(?:\.[0-9]+)*", text)
        return found[0] if found else None


def version_expectation(
    env: dict[str, str],
    variable: str,
    operator: str,
    literal: str,
    *,
    literal_first: bool,
) -> tuple[bool, Tri]:
    """(strict, want): what a version comparison must answer; not strict: sound only."""
    text = marker_text(variable, operator, literal, literal_first=literal_first)
    as_written = packaging_says(text, env)
    if operator == "===" or (literal_first and operator == "~="):
        return False, as_written
    wildcard = operator in ("==", "!=") and literal.endswith(".*")
    base = literal.removesuffix(".*") if wildcard else literal
    if "!" in base:
        return True, None
    if not is_version(base) or BIG_NUMBER.search(base):
        return False, as_written
    if str(Version(base)) != base:
        return False, as_written
    if not is_specifier(f"{operator}{literal}"):
        # uv turns a literal-first clause round; a local label is valid only after == and
        # != (PEP 440), so for < <= > >= it drops the clause: not certain.
        return True, None
    literals = {literal}
    if not wildcard and PLAIN_RELEASE.fullmatch(base) is None:
        literals.add(release_of(base) or literal)
    answers: set[Tri] = set()
    for reading in {env[variable], release_of(env[variable]) or env[variable]}:
        for written in literals:
            one = marker_text(variable, operator, written, literal_first=literal_first)
            answers.add(packaging_says(one, {**env, variable: reading}))
    return True, (answers.pop() if len(answers) == 1 else None)


Wrong = list[tuple[str, str, Tri, Tri]]  # (environment, marker, ours, expected)


def disagreements(cases: Wrong) -> str:
    shown = [
        f"{env_name}: {text!r} gave {got}, expected {want}"
        for env_name, text, got, want in cases[:12]
    ]
    return f"{len(cases)} wrong: " + "; ".join(shown)


@pytest.mark.parametrize("operator", ["==", "!=", "in", "not in"])
@pytest.mark.parametrize("variable", STRING_VARIABLES)
def test_a_plain_string_variable_is_judged_like_packaging_in_both_orders(
    variable: str, operator: str
) -> None:
    # Hole today for in and not in: the hand-written parser has no such operator and
    # answers None, so a marker such as sys_platform in 'win32' never rules a record out.
    wrong: Wrong = []
    for env_name, env in ENVIRONMENTS.items():
        for literal in STRING_LITERALS:
            for literal_first in BOTH_ORDERS:
                text = marker_text(
                    variable, operator, literal, literal_first=literal_first
                )
                want = packaging_says(text, env)
                got = evaluate_marker(text, env)
                if got is not want or want is None:
                    wrong.append((env_name, text, got, want))

    assert not wrong, disagreements(wrong)


@pytest.mark.parametrize("operator", ["<", "<=", ">", ">=", "~=", "==="])
@pytest.mark.parametrize("variable", STRING_VARIABLES)
def test_the_ordering_of_plain_strings_is_never_certain(
    variable: str, operator: str
) -> None:
    # Control: packaging compares such strings as text, which no marker means; only ==,
    # != and the membership operators are answered for a variable that is no version.
    for literal in ("a", "linux", "win32", "z", ""):
        for literal_first in BOTH_ORDERS:
            text = marker_text(variable, operator, literal, literal_first=literal_first)

            assert evaluate_marker(text, LINUX) is None, text


def test_a_version_variable_never_gets_an_answer_packaging_does_not_give() -> None:
    # Control (soundness over a broad matrix): wherever ours is certain, it is packaging's
    # answer as written. Where packaging cannot answer at all, nothing is promised but
    # "no error". The odd spellings (v prefix, blanks, leading zeros, case, big numbers)
    # are in the matrix too, and need only this.
    odd = ("v3.12", "V3.12", " 3.12", "3.12 ", "03.12", "3.012", "3.12.1RC1")
    odd += ("3.12.1-rc1", "3.12.1.rc1", "99999999999.0", "3.99999999999")
    wrong: Wrong = []
    for env_name, env in VERSION_ENVIRONMENTS.items():
        for variable in VERSION_VARIABLES:
            for operator in (*PEP_440_OPERATORS, "in", "not in"):
                for literal in (*VERSION_LITERALS, *odd):
                    for literal_first in BOTH_ORDERS:
                        text = marker_text(
                            variable, operator, literal, literal_first=literal_first
                        )
                        got = evaluate_marker(text, env)
                        want = packaging_says(text, env)
                        if got is not None and got is not want:
                            wrong.append((env_name, text, got, want))

    assert not wrong, disagreements(wrong)


@pytest.mark.parametrize("operator", PEP_440_OPERATORS)
@pytest.mark.parametrize("variable", VERSION_VARIABLES)
def test_a_version_variable_is_judged_by_every_pep_440_operator(
    variable: str, operator: str
) -> None:
    # Hole today: ~= and the wildcards of == and != are None. With the variable on the
    # left, every literal that makes a valid specifier is certain exactly when every
    # reading agrees (see version_expectation), and then it is packaging's answer.
    wrong: Wrong = []
    for env_name, env in VERSION_ENVIRONMENTS.items():
        for literal in VERSION_LITERALS:
            if not is_specifier(f"{operator}{literal}"):
                continue
            strict, want = version_expectation(
                env, variable, operator, literal, literal_first=False
            )
            text = marker_text(variable, operator, literal, literal_first=False)
            got = evaluate_marker(text, env)
            if got is not want and (strict or got is not None):
                wrong.append((env_name, text, got, want))

    assert not wrong, disagreements(wrong)


@pytest.mark.parametrize("operator", ["<", "<=", ">", ">=", "==", "!="])
@pytest.mark.parametrize("variable", VERSION_VARIABLES)
def test_a_version_variable_on_the_right_is_judged_by_packaging_too(
    variable: str, operator: str
) -> None:
    # The literal first: '3.11' < python_version. The same rule as on the left: certain
    # and packaging's exactly when every reading agrees, whenever the literal is a
    # version and the variable's value makes a valid specifier.
    wrong: Wrong = []
    for env_name, env in VERSION_ENVIRONMENTS.items():
        if not is_specifier(f"{operator}{env[variable]}"):
            continue
        for literal in VERSION_LITERALS:
            if not is_version(literal):
                continue
            strict, want = version_expectation(
                env, variable, operator, literal, literal_first=True
            )
            text = marker_text(variable, operator, literal, literal_first=True)
            got = evaluate_marker(text, env)
            if got is not want and (strict or got is not None):
                wrong.append((env_name, text, got, want))

    assert not wrong, disagreements(wrong)


@pytest.mark.parametrize("operator", ["in", "not in"])
@pytest.mark.parametrize("variable", VERSION_VARIABLES)
def test_membership_in_a_version_is_certain_only_when_both_readings_agree(
    variable: str, operator: str
) -> None:
    # Hole today (None for every in/not in). packaging tests for a substring; a list of
    # versions is read by whole items. Where they agree the answer is certain and
    # packaging's; where they differ (python_full_version 3.12.1 in '3.12.13': a
    # substring, no item) it must be None. It is also None when any item of the list is
    # not a plain release ('abc', '3.*', '3.12rc1'), even if another item matches: uv
    # reads only releases.
    wrong: Wrong = []
    for env_name, env in ENVIRONMENTS.items():
        for literal in VERSION_LITERALS:
            text = marker_text(variable, operator, literal, literal_first=False)
            substring = packaging_says(text, env)
            whole = env[variable] in literal.split()
            if operator == "not in":
                whole = not whole
            want = substring if substring is whole else None
            if not all(PLAIN_RELEASE.fullmatch(item) for item in literal.split()):
                want = None
            got = evaluate_marker(text, env)
            if got is not want:
                wrong.append((env_name, text, got, want))

    assert not wrong, disagreements(wrong)


def test_the_reviewers_substring_example_is_not_certain() -> None:
    # python_full_version 3.12.1 is a substring of '3.12.13' and no item of it.
    env = {**LINUX, "python_full_version": "3.12.1"}

    assert evaluate_marker("python_full_version in '3.12.13'", env) is None
    assert evaluate_marker("python_full_version not in '3.12.13'", env) is None
    assert evaluate_marker("python_full_version in '3.12.1 3.12.13'", env) is True
    assert evaluate_marker("python_full_version not in '3.12.1 3.12.13'", env) is False
    assert evaluate_marker("python_full_version in '3.11.2'", env) is False
    assert evaluate_marker("python_full_version not in '3.11.2'", env) is True


@pytest.mark.parametrize("operator", ["in", "not in"])
@pytest.mark.parametrize(
    "items",
    [
        "3.12.1 abc",
        "abc 3.12.1",
        "3.12.1 3.*",
        "3.12.1 3.12rc1",
        "3.12.1 3.12.1+local",
        "3.12.1 3.12.1.post1",
        "3.12.1 1!3.12.1",
    ],
)
def test_membership_with_a_list_item_that_is_no_plain_release_is_none(
    operator: str, items: str
) -> None:
    # Even when another item equals the variable, uv would not read the odd item as
    # packaging does, so the answer is None either way.
    env = {**LINUX, "python_full_version": "3.12.1"}

    assert evaluate_marker(f"python_full_version {operator} '{items}'", env) is None


# (marker, answer) on python_full_version 3.12.1: the readings 3.12.1 and 3.12.1 (release)
# against the literal as written and release-only. Certain where all readings agree.
FULL_VERSION_READINGS: tuple[tuple[str, Tri], ...] = (
    ("python_full_version <= '3.11.0a6'", False),
    ("python_full_version < '3.11.0rc1'", False),
    ("python_full_version >= '3.11.0a6'", True),
    ("python_full_version > '3.11.0a6'", True),
    ("python_full_version == '3.11.0a6'", False),
    ("python_full_version != '3.11.0a6'", True),
    ("'3.11.0a6' <= python_full_version", True),
    ("'3.11.0rc1' > python_full_version", False),
    ("'3.11.0a6' == python_full_version", False),
    ("python_full_version == '3.12.1rc1'", None),
    ("python_full_version != '3.12.1rc1'", None),
    ("python_full_version >= '3.12.1.post1'", None),
    ("python_full_version < '3.12.1rc1'", False),  # both readings: not below it
    ("python_full_version > '3.12.1rc1'", None),
    ("python_full_version <= '3.12.1.dev0'", None),
    ("python_full_version != '3.12.1+x'", None),
    ("python_full_version == '3.12.1+x'", None),
    ("'3.12.1rc1' < python_full_version", False),  # < excludes the bound's pre-releases
    ("'3.12.1.post1' <= python_full_version", None),
    ("python_full_version == '1!3.12.1'", None),
    ("python_full_version < '1!0'", None),
    ("'1!3.12.1' >= python_full_version", None),
)


@pytest.mark.parametrize(
    ("text", "want"),
    FULL_VERSION_READINGS,
    ids=[text for text, _ in FULL_VERSION_READINGS],
)
def test_a_version_comparison_is_certain_only_when_every_reading_agrees(
    text: str, want: Tri
) -> None:
    # Agreeing readings are certain (and are packaging's answer as written); readings
    # that disagree (3.12.1 == 3.12.1rc1 as written, == as a release) give None, and so
    # does an epoch. Coverage's python_full_version <= "3.11.0a6" must stay decidable.
    env = {**LINUX, "python_full_version": "3.12.1"}
    if want is not None:
        assert packaging_says(text, env) is want, "the table is packaging's"

    assert evaluate_marker(text, env) is want, text


RELEASE_CANDIDATE = {
    **LINUX,
    "python_version": "3.14",
    "python_full_version": "3.14.0rc1",
}
TRAILING_PLUS = {**LINUX, "python_full_version": "3.12.1+"}
ODD_INTERPRETERS: tuple[tuple[str, dict[str, str], str, Tri], ...] = (
    (
        "rc-below-older-release",
        RELEASE_CANDIDATE,
        "python_full_version < '3.11'",
        False,
    ),
    (
        "rc-above-older-release",
        RELEASE_CANDIDATE,
        "python_full_version >= '3.12'",
        True,
    ),
    (
        "rc-unequal-to-far-release",
        RELEASE_CANDIDATE,
        "python_full_version != '3.15'",
        True,
    ),
    (
        "rc-against-its-own-release",
        RELEASE_CANDIDATE,
        "python_full_version >= '3.14.0'",
        None,
    ),
    (
        "rc-not-below-its-own-release",
        RELEASE_CANDIDATE,
        "python_full_version < '3.14.0'",
        False,  # packaging excludes the bound's pre-releases, a release is not below it
    ),
    (
        "rc-equals-its-own-release",
        RELEASE_CANDIDATE,
        "python_full_version == '3.14.0'",
        None,
    ),
    (
        "rc-against-short-release",
        RELEASE_CANDIDATE,
        "python_full_version >= '3.14'",
        None,
    ),
    ("rc-literal-first", RELEASE_CANDIDATE, "'3.11' > python_full_version", False),
    ("plus-below-older-release", TRAILING_PLUS, "python_full_version < '3.11'", False),
    ("plus-above-older-release", TRAILING_PLUS, "python_full_version >= '3.12'", True),
    ("plus-below-newer-release", TRAILING_PLUS, "python_full_version >= '3.13'", False),
)


@pytest.mark.parametrize(
    ("env", "text", "want"),
    [(env, text, want) for _, env, text, want in ODD_INTERPRETERS],
    ids=[case for case, *_ in ODD_INTERPRETERS],
)
def test_an_interpreter_version_with_a_suffix_is_read_both_ways(
    env: dict[str, str], text: str, want: Tri
) -> None:
    # python_full_version 3.14.0rc1 or 3.12.1+: certain where the value as written and
    # its release agree, None where they do not (3.14.0rc1 >= 3.14.0 is False as
    # written and True as a release).
    if want is not None:
        assert packaging_says(text, env) is want, "the table is packaging's"

    assert evaluate_marker(text, env) is want, text


def test_a_marker_without_membership_is_unchanged_on_the_running_interpreter() -> None:
    # Control: with no environment given, the running interpreter answers, and packaging
    # agrees on markers that name only variables this module knows.
    major, minor = sys.version_info[:2]
    texts = [
        f"sys_platform == '{sys.platform}'",
        f"sys_platform != '{sys.platform}'",
        f"python_version >= '{major}.{minor}'",
        f"python_version < '{major}.{minor}'",
        "os_name == 'nt' or os_name == 'posix'",
    ]
    for text in texts:
        assert evaluate_marker(text) is packaging_says(text, {}), text


def test_membership_and_wildcards_on_the_running_interpreter_follow_packaging() -> None:
    # Hole today: in, not in, wildcards, ~= and === answer None with no environment too.
    other = other_platform()
    major, minor = sys.version_info[:2]
    texts = [
        f"python_version == '{major}.*'",
        f"python_version != '{major}.*'",
        f"python_version ~= '{major}.{minor - 1}'",
        f"sys_platform in '{sys.platform}'",
        f"sys_platform in '{other}'",
        f"sys_platform not in '{other}'",
        f"sys_platform not in '{sys.platform}'",
        f"'{sys.platform}' in sys_platform",
        f"'{other}' not in sys_platform",
        "os_name in 'posix nt'",
        "os_name not in 'posix nt'",
    ]
    for text in texts:
        assert evaluate_marker(text) is packaging_says(text, {}), text
    # `===` is no marker operator for uv: only soundness (None or packaging's answer).
    arbitrary = f"python_version === '{major}.{minor}'"
    assert evaluate_marker(arbitrary) in (None, packaging_says(arbitrary, {}))


# One atom of each answer on the linux environment: certain true, certain false, unknown.
ATOMS: dict[str, tuple[str, ...]] = {
    "T": ("sys_platform == 'linux'", "sys_platform in 'linux darwin'"),
    "F": ("sys_platform == 'win32'", "sys_platform not in 'linux darwin'"),
    "U": ("platform_release == '5'", "'5' in platform_release"),
}
TRUTH: dict[str, Tri] = {"T": True, "F": False, "U": None}


def k_and(*answers: Tri) -> Tri:
    if False in answers:
        return False
    return None if None in answers else True


def k_or(*answers: Tri) -> Tri:
    if True in answers:
        return True
    return None if None in answers else False


SHAPES: tuple[tuple[str, Callable[[Tri, Tri, Tri], Tri]], ...] = (
    ("{a} and {b}", lambda a, b, c: k_and(a, b)),
    ("{a} or {b}", lambda a, b, c: k_or(a, b)),
    ("{a} and {b} or {c}", lambda a, b, c: k_or(k_and(a, b), c)),
    ("{a} or {b} and {c}", lambda a, b, c: k_or(a, k_and(b, c))),
    ("({a} or {b}) and {c}", lambda a, b, c: k_and(k_or(a, b), c)),
    ("{a} and ({b} or {c})", lambda a, b, c: k_and(a, k_or(b, c))),
    ("({a} and {b}) or {c}", lambda a, b, c: k_or(k_and(a, b), c)),
    ("(({a} and ({b})) or ({c}))", lambda a, b, c: k_or(k_and(a, b), c)),
    ("({a})", lambda a, b, c: a),
)


@pytest.mark.parametrize("variant", [0, 1], ids=["comparison", "membership"])
@pytest.mark.parametrize(("shape", "formula"), SHAPES, ids=[s for s, _ in SHAPES])
def test_and_or_and_parentheses_are_three_valued(
    shape: str, formula: Callable[[Tri, Tri, Tri], Tri], variant: int
) -> None:
    # Hole today for the membership variant (every atom there is unknown to the old
    # parser, so nothing is ever False). False and None is False; True or None is True.
    wrong: Wrong = []
    for a, b, c in itertools.product("TFU", repeat=3):
        text = shape.format(
            a=ATOMS[a][variant], b=ATOMS[b][variant], c=ATOMS[c][variant]
        )
        want = formula(TRUTH[a], TRUTH[b], TRUTH[c])
        got = evaluate_marker(text, LINUX)
        if got is not want:
            wrong.append((f"{a}{b}{c}", text, got, want))
        if "U" not in (a, b, c):
            assert packaging_says(text, LINUX) is want, text  # the table is packaging's

    assert not wrong, disagreements(wrong)


EXTRA_CASES: tuple[tuple[str, dict[str, str], Tri], ...] = (
    ("extra == 'a'", {}, None),
    ("extra != 'a'", {}, None),
    ("'a' == extra", {}, None),
    ("extra == 'a' and extra == 'b'", {}, None),
    ("extra == 'a' or extra == 'b'", {}, None),
    ("(extra == 'a') and (extra == 'b')", {}, None),
    ("extra == 'a' and sys_platform == 'win32'", {}, False),
    ("extra == 'a' and sys_platform == 'linux'", {}, None),
    ("extra == 'a' or sys_platform == 'linux'", {}, True),
    ("extra == 'a' or sys_platform == 'win32'", {}, None),
    ("extra == 'a'", {"extra": "a"}, True),
    ("extra == 'a'", {"extra": "b"}, False),
    ("extra != 'a'", {"extra": "a"}, False),
    ("extra != 'a'", {"extra": "b"}, True),
    ("'a' == extra", {"extra": "a"}, True),
    ("extra == 'a' or extra == 'b'", {"extra": "b"}, True),
    ("extra == 'a' and sys_platform == 'linux'", {"extra": "a"}, True),
    ("extra == 'a' and sys_platform == 'win32'", {"extra": "a"}, False),
)


@pytest.mark.parametrize(
    ("text", "given", "want"),
    EXTRA_CASES,
    ids=[f"{text}|{sorted(given.values())}" for text, given, _ in EXTRA_CASES],
)
def test_an_extra_is_unknown_until_the_environment_gives_one(
    text: str, given: dict[str, str], want: Tri
) -> None:
    # Control: packaging would call an absent extra the empty string and answer False; a
    # package may be wanted through any extra, so without a value the answer is None.
    # With a value it is known. Several extras ('a' and 'b') are never decided without
    # one.
    assert evaluate_marker(text, {**LINUX, **given}) is want, text


UNKNOWN_MARKERS: tuple[tuple[str, str], ...] = (
    ("empty", ""),
    ("blank", "   "),
    ("unknown-variable", "foo == 'bar'"),
    ("unknown-variable-after-false", "sys_platform == 'win32' and foo == 'x'"),
    ("unknown-variable-before-true", "foo == 'x' or sys_platform == 'linux'"),
    ("bare-word-value", "sys_platform == linux"),
    ("variable-alone", "sys_platform"),
    ("operator-alone", "sys_platform =="),
    ("value-missing", "sys_platform == and os_name == 'posix'"),
    ("single-equals", "sys_platform = 'x'"),
    ("single-equals-true-looking", "sys_platform = 'linux'"),
    ("angle-brackets", "sys_platform <> 'x'"),
    ("trailing-text", "sys_platform == 'linux' garbage"),
    ("trailing-semicolon", "sys_platform == 'linux' ;"),
    ("trailing-and", "sys_platform == 'linux' and"),
    ("trailing-and-after-false", "sys_platform == 'win32' and"),
    ("leading-and", "and sys_platform == 'linux'"),
    ("doubled-or", "sys_platform == 'linux' or or os_name == 'posix'"),
    ("open-parenthesis", "(sys_platform == 'linux'"),
    ("close-parenthesis", "sys_platform == 'linux')"),
    ("empty-parentheses", "()"),
    ("unclosed-quote", "sys_platform == 'linux"),
    ("mixed-quotes", "sys_platform == \"linux'"),
    ("two-comparisons-no-joiner", "sys_platform == 'linux' os_name == 'posix'"),
    ("negation", "not sys_platform == 'win32'"),
    ("false-and-invalid-tail", "sys_platform == 'win32' and (os_name =="),
    ("true-or-invalid-tail", "sys_platform == 'linux' or (os_name =="),
)


@pytest.mark.parametrize(
    "text", [text for _, text in UNKNOWN_MARKERS], ids=[c for c, _ in UNKNOWN_MARKERS]
)
def test_text_packaging_does_not_parse_is_none(text: str) -> None:
    # The whole text must be a marker, so a certain half never decides a broken whole.
    assert not packaging_parses(text), "the case is meant to be invalid"

    assert evaluate_marker(text, LINUX) is None
    assert evaluate_marker(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "platform_release == '5'",
        "platform_version == '1'",
        "implementation_version == '3.12.1'",
        "'x' in platform_release",
        "platform_release > '1'",
    ],
)
def test_a_variable_the_environment_lacks_is_none(text: str) -> None:
    assert packaging_parses(text)

    assert evaluate_marker(text, LINUX) is None


def test_very_deep_nesting_and_huge_numbers_never_raise() -> None:
    # An error would take the gate down; None (or a bool) is the only acceptable answer.
    depth = 100_000
    deep = "(" * depth + "sys_platform == 'linux'" + ")" * depth
    deep_or = "(sys_platform == 'win32' or " * 2000 + "os_name == 'posix'" + ")" * 2000
    digits = "9" * 6000
    huge = [
        f"python_version >= '{digits}'",
        f"python_version == '{digits}'",
        f"python_full_version < '1.{digits}'",
        f"python_version ~= '{digits}.{digits}'",
        f"python_version == '{digits}.*'",
        f"'{digits}' <= python_version",
        f"python_version in '{digits}'",
        f"sys_platform == '{digits}'",
        "python_version >= '" + ".".join(["9"] * 50_000) + "'",
    ]
    for text in [deep, deep_or, *huge]:
        assert evaluate_marker(text, LINUX) in (True, False, None)
        assert evaluate_marker(text) in (True, False, None)

    assert evaluate_marker(deep, LINUX) is None


def test_ordinary_nesting_still_gives_a_certain_answer() -> None:
    # Control: nesting packaging itself reads (a few dozen levels) is not "too deep".
    text = "(" * 20 + "sys_platform == 'linux'" + ")" * 20

    assert packaging_says(text, LINUX) is True
    assert evaluate_marker(text, LINUX) is True


# The license decision: a membership marker that is certainly false takes a locked
# record out of the check (with a reviewed override it passes), one that is true or
# unknown does not.
def excluding_membership_markers() -> list[tuple[str, str]]:
    other = other_platform()
    return [
        ("sys-platform-in-other", f"sys_platform in '{other}'"),
        ("sys-platform-reversed", f"'{other}' in sys_platform"),
        ("os-name-not-in-both", "os_name not in 'posix nt'"),
        ("python-version-in-old", "python_version in '2.7 3.8'"),
        ("false-and-unknown", f"sys_platform in '{other}' and extra == 'speed'"),
        ("false-in-parentheses", f"(sys_platform in '{other}') or (os_name in 'zz')"),
    ]


EXCLUDING = excluding_membership_markers()


@pytest.mark.parametrize(
    ("case", "marker"), EXCLUDING, ids=[case for case, _ in EXCLUDING]
)
def test_a_record_excluded_by_a_membership_marker_passes_with_its_override(
    tmp_path: Path, case: str, marker: str
) -> None:
    # Hole today: in and not in are unknown to the parser, so the record counts as active
    # and the missing install is license.not_installed whatever the override says.
    result = license_result(
        tmp_path, inactive_files(marker), reviewed=[(PACKAGE, "1.0")]
    )

    assert result.status is GateStatus.PASS, f"{case}: {result}"
    assert result.findings == ()


def keeping_membership_markers() -> list[tuple[str, str]]:
    other = other_platform()
    return [
        ("sys-platform-in-self", f"sys_platform in '{sys.platform}'"),
        ("sys-platform-reversed", f"'{sys.platform}' in sys_platform"),
        ("sys-platform-not-in-other", f"sys_platform not in '{other}'"),
        ("true-or-unknown", f"sys_platform in '{sys.platform}' or extra == 'speed'"),
        ("unknown-membership", "platform_release in '5'"),
        ("unknown-extra", "extra == 'speed'"),
    ]


KEEPING = keeping_membership_markers()


@pytest.mark.parametrize(("case", "marker"), KEEPING, ids=[case for case, _ in KEEPING])
def test_a_record_no_membership_marker_can_exclude_is_still_not_installed(
    tmp_path: Path, case: str, marker: str
) -> None:
    # Control: a true or unknown membership marker never takes a record out of the
    # check, so an override does not excuse the missing install.
    result = license_result(
        tmp_path, inactive_files(marker), reviewed=[(PACKAGE, "1.0")]
    )

    assert result.status is GateStatus.FAIL, f"{case}: {result}"
    assert "license.not_installed" in [item.rule for item in result.findings], case


# --- adversarial review: backslash literals in compound markers, odd list items ----------
# A literal holding a backslash cannot be decided (uv and packaging may read the escape
# differently), so its comparison is None, and the three-valued rules do the rest:
# True or None is True, False and None is False, True and None is None.
BACKSLASH_COMPOUNDS: tuple[tuple[str, Tri], ...] = (
    ('python_version >= "3" or os_name == "a{b}b"', True),
    ('os_name == "a{b}b" or python_version >= "3"', True),
    ('python_version < "3" and os_name == "a{b}b"', False),
    ('os_name == "a{b}b" and python_version < "3"', False),
    ('python_version >= "3" and os_name != "a{b}b"', None),
    ('os_name != "a{b}b" and python_version >= "3"', None),
    ('python_version < "3" or os_name == "a{b}b"', None),
    ('os_name == "a{b}b"', None),
    ('os_name != "a{b}b"', None),
)


@pytest.mark.parametrize("slashes", ["\\\\", "\\"], ids=["two", "one"])
@pytest.mark.parametrize(
    ("template", "want"),
    BACKSLASH_COMPOUNDS,
    ids=[template.format(b="~") for template, _ in BACKSLASH_COMPOUNDS],
)
def test_a_backslash_literal_is_not_certain_and_the_rest_decides(
    template: str, want: Tri, slashes: str
) -> None:
    text = template.format(b=slashes)

    assert evaluate_marker(text, LINUX) is want, text


@pytest.mark.parametrize("operator", ["in", "not in"])
@pytest.mark.parametrize("variable", VERSION_VARIABLES)
@pytest.mark.parametrize(
    "items",
    [
        "3_12",
        "foo",
        "3.*",
        "1!3.12",
        "3.12 3_12",
        "3.11 foo 3.12",
        "3.12 3.*",
        "3.12 1!3.12",
        "foo 3.12",
    ],
)
def test_a_list_item_that_is_no_plain_release_makes_membership_none(
    variable: str, operator: str, items: str
) -> None:
    # Control for the items not covered above (an underscore, a word, a wildcard, an
    # epoch), alone and next to an item that equals the variable.
    assert evaluate_marker(f"{variable} {operator} '{items}'", LINUX) is None


def test_a_version_variable_against_an_epoch_literal_is_none() -> None:
    # Control: an epoch is not a plain release, whichever operator or side.
    for operator in ("==", "!=", "<", ">=", "~="):
        assert (
            evaluate_marker(f"python_full_version {operator} '1!3.12.1'", LINUX) is None
        )
        assert (
            evaluate_marker(f"'1!3.12.1' {operator} python_full_version", LINUX) is None
        )


def undecidable_version_markers() -> list[tuple[str, str]]:
    running = platform.python_version()
    return [
        ("post-release-of-running", f"python_full_version >= '{running}.post1'"),
        (
            "post-release-of-running-reversed",
            f"'{running}.post1' <= python_full_version",
        ),
        ("version-in-a-word", "python_version in 'foo'"),
        ("version-not-in-a-word", "python_version not in 'foo'"),
        ("epoch", f"python_full_version >= '1!{running}'"),
    ]


UNDECIDABLE = undecidable_version_markers()


@pytest.mark.parametrize("reviewed", [False, True], ids=["no-override", "override"])
@pytest.mark.parametrize(
    ("case", "marker"), UNDECIDABLE, ids=[case for case, _ in UNDECIDABLE]
)
def test_a_package_behind_an_undecidable_version_marker_is_not_installed_not_a_pass(
    tmp_path: Path, case: str, marker: str, reviewed: bool
) -> None:
    # The edge is not certainly off (packaging alone would say False for the post-release
    # and the word): the record counts as active and the missing install is
    # license.not_installed. A reviewed override never excuses an active record (the
    # helpers in this file expect FAIL with that rule both with and without one).
    result = license_result(
        tmp_path,
        inactive_files(marker),
        reviewed=[(PACKAGE, "1.0")] if reviewed else [],
    )

    assert result.status is GateStatus.FAIL, f"{case}: {result}"
    assert "license.not_installed" in [item.rule for item in result.findings], case
