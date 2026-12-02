"""S0-1 B1: a dependency declared in pyproject.toml must be in uv.lock, and CI must say so.

The licenses gate compares the pyproject dependencies with the root package recorded in
uv.lock (rule license.lock_stale), offline. CI syncs with --frozen, never --locked (S0-1c Y1:
--locked stopped the job before the gates could name the rule).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any, cast

import pytest
from repo_support import (
    CI_WORKFLOW,
    GateRun,
    Repo,
    gate_findings,
    gate_result,
    load_yaml_mapping,
)
from s01_support import (
    EQUIVALENT_SPELLINGS,
    INVALID_SPECIFIERS,
    VALID_SPECIFIERS,
    commit_files,
    license_result,
    pyproject_text,
)

from grithstow.gates.models import GateStatus


def lock_text(requires: str) -> str:
    """uv.lock with the root package (virtual ".") and the given requires-dist line."""
    return (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        "dependencies = [\n"
        '    { name = "pyyaml" },\n'
        "]\n\n"
        "[package.metadata]\n"
        f"requires-dist = [{requires}]\n\n"
        # Changed for S0-1 R1: the graph must be closed, so pyyaml has its own record
        # (the old fixture named it as an edge only and still expected a pass).
        "[[package]]\n"
        'name = "pyyaml"\n'
        f'version = "{metadata.version("pyyaml")}"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )


MATCHING_REQUIRES = '{ name = "pyyaml", specifier = ">=6.0" }'
DRIFTED_REQUIRES = '{ name = "pyyaml", specifier = ">=5.0" }'


def uv_sync_commands() -> list[str]:
    workflow = load_yaml_mapping(CI_WORKFLOW)
    jobs = cast(dict[str, dict[str, Any]], workflow["jobs"])
    commands: list[str] = []
    for job in jobs.values():
        for step in cast(list[dict[str, Any]], job["steps"]):
            run = step.get("run")
            if isinstance(run, str):
                commands.extend(line for line in run.splitlines() if "uv sync" in line)
    return commands


def test_ci_syncs_the_environment_frozen() -> None:
    commands = uv_sync_commands()

    assert commands, "CI does not sync the locked environment"
    for command in commands:
        words = command.split()
        assert "--frozen" in words, command
        assert "--locked" not in words, command


def test_ci_still_lets_uv_check_the_lock_after_the_gates() -> None:
    # --frozen must not lose uv's own verdict on the lock: a later step that always runs.
    workflow = load_yaml_mapping(CI_WORKFLOW)
    jobs = cast(dict[str, dict[str, Any]], workflow["jobs"])
    for job in jobs.values():
        steps = cast(list[dict[str, Any]], job["steps"])
        gate_at = next(
            number
            for number, step in enumerate(steps)
            if "tools/gates/run_all.sh" in str(step.get("run"))
        )
        checks = [
            step
            for step in steps[gate_at + 1 :]
            if "uv lock --check" in str(step.get("run"))
        ]
        assert len(checks) == 1, "no step after the gates runs uv lock --check"
        assert "always()" in str(checks[0].get("if")), checks[0]
        assert not checks[0].get("continue-on-error"), checks[0]
        assert "||" not in str(checks[0]["run"]), checks[0]


def test_dependency_missing_from_the_lock_fails_the_licenses_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("lock-missing-dependency")
    commit_files(
        repo,
        {
            "pyproject.toml": pyproject_text(["pyyaml>=6.0", "zz-unlocked-demo>=1.0"]),
            "uv.lock": lock_text(MATCHING_REQUIRES),
        },
    )

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.lock_stale" in rules, f"rules were {rules}"


def test_specifier_drift_from_the_lock_fails_the_licenses_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("lock-drifted-specifier")
    commit_files(
        repo,
        {
            "pyproject.toml": pyproject_text(["pyyaml>=6.0"]),
            "uv.lock": lock_text(DRIFTED_REQUIRES),
        },
    )

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.lock_stale" in rules, f"rules were {rules}"


def test_lock_that_matches_pyproject_passes_the_licenses_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("lock-matching")
    commit_files(
        repo,
        {
            "pyproject.toml": pyproject_text(["pyyaml>=6.0"]),
            "uv.lock": lock_text(MATCHING_REQUIRES),
        },
    )

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


# --- S0-1b V3: every version specifier is validated as PEP 440, in every table -----------
# A specifier is accepted only when the operator and the version are valid together, and
# an empty clause (a leading, trailing or doubled comma, or a comma alone) is rejected
# before anything is parsed. Every caller of the one helper is covered: the project's
# dependencies, optional dependencies and groups, tool.uv.dev-dependencies, the build
# requires and the build constraints, tool.uv.constraint-dependencies and
# tool.uv.override-dependencies, and the specifier uv.lock records for the project.
# Valid forms (>=v1.0, ==1.*, ===1.0, "== 1.0", ranges, equivalent spellings in the
# manifest and the lock) stay green. The locked package is installed (MIT) at 1.0.
SPEC_PACKAGE = "zzspecdemo"
SPEC_VERSION = "1.0"
LOCK_HEAD = (
    "version = 1\n"
    'requires-python = "==3.12.*"\n\n'
    "[[package]]\n"
    'name = "fixture"\n'
    'version = "0.0.1"\n'
    'source = { virtual = "." }\n'
)
SPEC_RECORD = (
    "\n[[package]]\n"
    f'name = "{SPEC_PACKAGE}"\n'
    f'version = "{SPEC_VERSION}"\n'
    'source = { registry = "https://pypi.org/simple" }\n'
)
MANIFEST_HEAD = '[project]\nname = "fixture"\nversion = "0.0.1"\n'
EDGE = f'    {{ name = "{SPEC_PACKAGE}" }},\n'


def quoted(text: str) -> str:
    return json.dumps(text)


def caller_files(
    caller: str, spec: str, lock_spec: str | None = None
) -> dict[str, str]:
    """pyproject.toml and uv.lock with the requirement `SPEC_PACKAGE + spec` in one table.

    `lock_spec` is what uv.lock records for it (default: the same text).
    """
    requirement = quoted(f"{SPEC_PACKAGE}{spec}")
    recorded = quoted(spec if lock_spec is None else lock_spec)
    empty_metadata = "\n[package.metadata]\nrequires-dist = []\n"
    if caller == "dependencies":
        manifest = f"{MANIFEST_HEAD}dependencies = [{requirement}]\n"
        lock = (
            f"{LOCK_HEAD}dependencies = [\n{EDGE}]\n\n[package.metadata]\n"
            f'requires-dist = [{{ name = "{SPEC_PACKAGE}", specifier = {recorded} }}]\n'
            f"{SPEC_RECORD}"
        )
    elif caller == "optional-dependencies":
        manifest = (
            f"{MANIFEST_HEAD}dependencies = []\n\n[project.optional-dependencies]\n"
            f"speed = [{requirement}]\n"
        )
        lock = (
            f"{LOCK_HEAD}\n[package.optional-dependencies]\nspeed = [\n{EDGE}]\n\n"
            "[package.metadata]\nrequires-dist = [\n"
            f'    {{ name = "{SPEC_PACKAGE}", marker = "extra == \'speed\'", '
            f"specifier = {recorded} }},\n]\n"
            'provides-extras = ["speed"]\n'
            f"{SPEC_RECORD}"
        )
    elif caller in ("dependency-groups", "tool.uv.dev-dependencies"):
        if caller == "dependency-groups":
            table = f"\n[dependency-groups]\ndev = [{requirement}]\n"
        else:
            table = f"\n[tool.uv]\ndev-dependencies = [{requirement}]\n"
        manifest = f"{MANIFEST_HEAD}dependencies = []\n{table}"
        lock = (
            f"{LOCK_HEAD}\n[package.dev-dependencies]\ndev = [\n{EDGE}]\n"
            f"{empty_metadata}\n[package.metadata.requires-dev]\n"
            f'dev = [{{ name = "{SPEC_PACKAGE}", specifier = {recorded} }}]\n'
            f"{SPEC_RECORD}"
        )
    elif caller == "build-system.requires":
        manifest = (
            f"{MANIFEST_HEAD}dependencies = []\n\n[build-system]\n"
            f'requires = [{requirement}]\nbuild-backend = "setuptools.build_meta"\n'
        )
        lock = f"{LOCK_HEAD}{empty_metadata}{SPEC_RECORD}"
    elif caller == "build-constraint-dependencies":
        manifest = (
            f"{MANIFEST_HEAD}dependencies = []\n\n[tool.uv]\n"
            f"build-constraint-dependencies = [{requirement}]\n"
        )
        lock = f"{LOCK_HEAD}{empty_metadata}{SPEC_RECORD}"
    elif caller == "constraint-dependencies":
        manifest = (
            f"{MANIFEST_HEAD}dependencies = []\n\n[tool.uv]\n"
            f"constraint-dependencies = [{requirement}]\n"
        )
        lock = f"{LOCK_HEAD}{empty_metadata}"
    elif caller == "override-dependencies":
        manifest = (
            f"{MANIFEST_HEAD}dependencies = []\n\n[tool.uv]\n"
            f"override-dependencies = [{requirement}]\n"
        )
        lock = f"{LOCK_HEAD}{empty_metadata}"
    else:
        raise AssertionError(caller)
    return {"pyproject.toml": manifest, "uv.lock": lock}


# Callers where a valid specifier must pass. override-dependencies is not one of them: the
# gate does not record that table at all (license.lock_stale for any entry), valid or not.
GREEN_CALLERS = (
    "dependencies",
    "optional-dependencies",
    "dependency-groups",
    "tool.uv.dev-dependencies",
    "build-system.requires",
    "build-constraint-dependencies",
    "constraint-dependencies",
)
BUILD_CALLERS = ("build-system.requires", "build-constraint-dependencies")


@pytest.mark.parametrize("caller", [*GREEN_CALLERS, "override-dependencies"])
@pytest.mark.parametrize(
    ("case", "spec"), INVALID_SPECIFIERS, ids=[case for case, _ in INVALID_SPECIFIERS]
)
def test_an_invalid_specifier_blocks_in_every_table(
    tmp_path: Path, caller: str, case: str, spec: str
) -> None:
    # Hole today: ~=1, a local version after an ordered operator and a wildcard after one
    # are accepted by the hand-written grammar. A packaging parser that drops empty
    # clauses would open the comma cases (rejected today) the same way.
    result = license_result(
        tmp_path, caller_files(caller, spec), installed=[(SPEC_PACKAGE, SPEC_VERSION)]
    )

    rules = [item.rule for item in result.findings]
    assert result.status is not GateStatus.PASS, f"{caller} {case}: {rules}"
    if caller in BUILD_CALLERS:
        assert "license.unresolved" in rules, f"{caller} {case}: rules were {rules}"


@pytest.mark.parametrize("caller", GREEN_CALLERS)
@pytest.mark.parametrize(
    ("case", "spec"), VALID_SPECIFIERS, ids=[case for case, _ in VALID_SPECIFIERS]
)
def test_a_valid_specifier_passes_in_every_table(
    tmp_path: Path, caller: str, case: str, spec: str
) -> None:
    # Control (and hole today for >=v1.0, ===1.0 and ==v1.0 in the tables that read the
    # specifier): the same text in the manifest and in the lock, satisfied by 1.0.
    result = license_result(
        tmp_path, caller_files(caller, spec), installed=[(SPEC_PACKAGE, SPEC_VERSION)]
    )

    assert result.status is GateStatus.PASS, f"{caller} {case}: {result}"
    assert result.findings == ()


@pytest.mark.parametrize("caller", ["dependencies", "optional-dependencies"])
@pytest.mark.parametrize(
    ("manifest_spec", "lock_spec"),
    EQUIVALENT_SPELLINGS,
    ids=[f"{left}~{right}" for left, right in EQUIVALENT_SPELLINGS],
)
def test_equivalent_spellings_in_the_manifest_and_the_lock_match(
    tmp_path: Path, caller: str, manifest_spec: str, lock_spec: str
) -> None:
    # Control: spaces and clause order differ, the requirement does not: no lock_stale.
    files = caller_files(caller, manifest_spec, lock_spec)

    result = license_result(tmp_path, files, installed=[(SPEC_PACKAGE, SPEC_VERSION)])

    assert result.status is GateStatus.PASS, result
    assert result.findings == ()


@pytest.mark.parametrize("caller", ["dependencies", "optional-dependencies"])
@pytest.mark.parametrize(
    ("case", "lock_spec"),
    INVALID_SPECIFIERS,
    ids=[case for case, _ in INVALID_SPECIFIERS],
)
def test_an_invalid_specifier_in_the_lock_alone_blocks(
    tmp_path: Path, caller: str, case: str, lock_spec: str
) -> None:
    # The manifest is valid; uv.lock records an invalid specifier for the same package.
    files = caller_files(caller, ">=1.0", lock_spec)

    result = license_result(tmp_path, files, installed=[(SPEC_PACKAGE, SPEC_VERSION)])

    assert result.status is not GateStatus.PASS, f"{caller} {case}: {result}"


def test_a_specifier_that_drifted_from_the_lock_is_still_stale(
    tmp_path: Path,
) -> None:
    # Control: parsing must not make unlike specifiers equal.
    files = caller_files("dependencies", ">=1.0", ">=1.1")

    result = license_result(tmp_path, files, installed=[(SPEC_PACKAGE, SPEC_VERSION)])

    assert "license.lock_stale" in [item.rule for item in result.findings]


# --- S0-1b W2: a wildcard belongs to == and != only -------------------------------------
# PEP 440 allows `.*` after == and != and nowhere else. `===` compares text, so ===1.*
# names no version; the ordered and compatible operators reject a wildcard too. Every
# table that reads a specifier must call such a clause malformed: constraint-dependencies
# is the one whose entries are never compared with a locked version afterwards, so a
# wildcard that slips through there is simply accepted. ==1.* and !=1.* stay valid.
# Each run reads files (about 0.15 s), so the whole list runs through the table that is
# never compared afterwards and a core of seven through every other table.
WILDCARD_INVALID: tuple[tuple[str, str], ...] = (
    ("arbitrary-wildcard", "===1.*"),
    ("arbitrary-two-segments", "===1.0.*"),
    ("arbitrary-three-segments", "===1.0.0.*"),
    ("arbitrary-v-prefix", "===v1.*"),
    ("arbitrary-epoch", "===1!1.*"),
    ("arbitrary-pre-release", "===1.0rc1.*"),
    ("arbitrary-spaced", "=== 1.*"),
    ("arbitrary-second-clause", ">=0.5,===1.*"),
    ("arbitrary-first-clause", "===1.*,>=0.5"),
    ("ge-wildcard", ">=1.*"),
    ("le-wildcard", "<=1.*"),
    ("gt-wildcard", ">1.*"),
    ("lt-two-segments", "<1.0.*"),
    ("compatible-wildcard", "~=1.*"),
    ("compatible-two-segments", "~=1.0.*"),
    ("compatible-three-segments", "~=1.0.0.*"),
    ("equal-double-wildcard", "==1.*.*"),
    ("equal-bare-wildcard", "==*"),
    ("equal-wildcard-inside", "==1.*.0"),
    ("not-equal-double-wildcard", "!=1.*.*"),
    ("equal-wildcard-with-local", "==1.*+x"),
)
WILDCARD_CORE = frozenset(
    {
        "arbitrary-wildcard",
        "arbitrary-two-segments",
        "arbitrary-second-clause",
        "ge-wildcard",
        "compatible-wildcard",
        "compatible-two-segments",
        "equal-double-wildcard",
    }
)
WILDCARD_RUNS = [
    (caller, case, spec)
    for caller in [*GREEN_CALLERS, "override-dependencies"]
    for case, spec in WILDCARD_INVALID
    if caller == "constraint-dependencies" or case in WILDCARD_CORE
]
WILDCARD_VALID: tuple[tuple[str, str], ...] = (
    ("equal-wildcard", "==1.*"),
    ("not-equal-wildcard", "!=2.*"),
    ("range-with-a-wildcard", ">=0.5,!=2.*"),
    ("equal-and-not-equal-wildcards", "==1.0.*,!=1.1.*"),
)
# Valid specifiers that the locked 1.0 does not meet: for the one table that never
# compares (constraint-dependencies) they are still valid, so nothing is reported.
WILDCARD_VALID_UNMET: tuple[tuple[str, str], ...] = (
    ("equal-other-major", "==2.*"),
    ("not-equal-own-major", "!=1.*"),
    ("not-equal-own-minor", "!=1.0.*"),
)


@pytest.mark.parametrize(
    ("caller", "case", "spec"),
    WILDCARD_RUNS,
    ids=[f"{caller}-{case}" for caller, case, _ in WILDCARD_RUNS],
)
def test_a_wildcard_after_any_operator_but_equal_blocks_in_every_table(
    tmp_path: Path, caller: str, case: str, spec: str
) -> None:
    # Hole today for ===: the wildcard is cut off before the version is checked, so
    # ===1.* reads as version 1, and constraint-dependencies never compares it later.
    result = license_result(
        tmp_path, caller_files(caller, spec), installed=[(SPEC_PACKAGE, SPEC_VERSION)]
    )

    rules = [item.rule for item in result.findings]
    assert result.status is not GateStatus.PASS, f"{caller} {case}: {rules}"
    if caller in BUILD_CALLERS:
        assert "license.unresolved" in rules, f"{caller} {case}: rules were {rules}"


@pytest.mark.parametrize("caller", GREEN_CALLERS)
@pytest.mark.parametrize(
    ("case", "spec"), WILDCARD_VALID, ids=[case for case, _ in WILDCARD_VALID]
)
def test_a_wildcard_after_equal_or_not_equal_passes_in_every_table(
    tmp_path: Path, caller: str, case: str, spec: str
) -> None:
    # Control: == and != take a wildcard, and 1.0 meets each of these.
    result = license_result(
        tmp_path, caller_files(caller, spec), installed=[(SPEC_PACKAGE, SPEC_VERSION)]
    )

    assert result.status is GateStatus.PASS, f"{caller} {case}: {result}"
    assert result.findings == ()


@pytest.mark.parametrize(
    ("case", "spec"),
    WILDCARD_VALID_UNMET,
    ids=[case for case, _ in WILDCARD_VALID_UNMET],
)
def test_a_valid_wildcard_constraint_is_not_compared_with_the_locked_version(
    tmp_path: Path, case: str, spec: str
) -> None:
    # Control: over-correcting W2 must not turn the one table that is only validated into
    # one that is compared: ==2.* is a constraint, not a requirement the lock must meet.
    result = license_result(
        tmp_path,
        caller_files("constraint-dependencies", spec),
        installed=[(SPEC_PACKAGE, SPEC_VERSION)],
    )

    assert result.status is GateStatus.PASS, f"{case}: {result}"
    assert result.findings == ()


# --- S0-1b W3: an empty pair of parentheses is empty whatever blank it holds -------------
# PEP 508 writes a specifier after the name either bare or in parentheses. `name ()` has
# no clause and `name (>=1.0,)` or `name (,>=1.0)` has an empty one, so each is malformed;
# a pair holding only spaces or tabs is empty too, wherever the blanks stand (before the
# bracket, inside it, after it). Blanks around a real clause are fine, with or without
# extras. uv.lock records the specifier as plain text, so the lock side is the bare form
# (nothing for an empty pair). Every mix of blanks runs through constraint-dependencies;
# a core of six mixes runs through each other table (about 0.15 s a run).
BLANKS = ("", " ", "\t", " \t", "\t ", "\t\t")
OUTSIDE = ("", " ", "\t")
OTHER_TABLES = (
    "dependencies",
    "optional-dependencies",
    "dependency-groups",
    "tool.uv.dev-dependencies",
    "build-system.requires",
    "build-constraint-dependencies",
    "override-dependencies",
)
EMPTY_PAIRS_FULL = [
    f"{before}({inside}){after}"
    for before in OUTSIDE
    for inside in BLANKS
    for after in OUTSIDE
]
EMPTY_PAIRS_CORE = ["(\t)", "( \t)", "(\t )", "\t(\t)\t", " ( ) ", "(\t\t)"]
EMPTY_PAIR_RUNS = [
    *(("constraint-dependencies", spec) for spec in EMPTY_PAIRS_FULL),
    *((caller, spec) for caller in OTHER_TABLES for spec in EMPTY_PAIRS_CORE),
]
# A comma with only blanks on one side, inside parentheses: an empty clause.
EMPTY_CLAUSE_FORMS = [
    ">=1.0,\t",
    ">=1.0, \t",
    "\t,>=1.0",
    " \t,>=1.0",
    ">=1.0,\t,<2.0",
]
EMPTY_CLAUSE_RUNS = [
    *(
        ("constraint-dependencies", f"{before}({inside}){after}")
        for inside in EMPTY_CLAUSE_FORMS
        for before, after in (("", ""), ("\t", "\t"), (" ", " "))
    ),
    *(
        (caller, f"\t({inside})\t")
        for caller in OTHER_TABLES
        for inside in EMPTY_CLAUSE_FORMS
    ),
]
# (as written after the name, as uv.lock records it)
PARENTHESIZED: tuple[tuple[str, str], ...] = (
    ("(>=1.0)", ">=1.0"),
    ("( >=1.0 )", ">=1.0"),
    ("(\t>=1.0\t)", ">=1.0"),
    ("\t(>=1.0)\t", ">=1.0"),
    (" ( \t>=1.0 \t) ", ">=1.0"),
    ("(\t>=0.5\t,\t<2.0\t)", ">=0.5,<2.0"),
    ("(==1.*)", "==1.*"),
)


def shown(text: str) -> str:
    return text.replace("\t", "<TAB>").replace(" ", "<SP>")


@pytest.mark.parametrize(
    ("caller", "spec"),
    EMPTY_PAIR_RUNS,
    ids=[f"{caller}-{shown(spec)}" for caller, spec in EMPTY_PAIR_RUNS],
)
def test_blank_parentheses_are_malformed_in_every_table(
    tmp_path: Path, caller: str, spec: str
) -> None:
    # Hole today: a tab inside the pair is not removed with the spaces, so the pair is no
    # longer empty to the guard and the clause list is the empty one: any version. (The
    # lock records no specifier, which is what an unconstrained requirement matches.)
    result = license_result(
        tmp_path,
        caller_files(caller, spec, ""),
        installed=[(SPEC_PACKAGE, SPEC_VERSION)],
    )

    assert result.status is not GateStatus.PASS, f"{caller} {shown(spec)}: {result}"


@pytest.mark.parametrize(
    ("caller", "spec"),
    EMPTY_CLAUSE_RUNS,
    ids=[f"{caller}-{shown(spec)}" for caller, spec in EMPTY_CLAUSE_RUNS],
)
def test_parentheses_with_an_empty_clause_are_malformed_in_every_table(
    tmp_path: Path, caller: str, spec: str
) -> None:
    # Control: a comma with only blanks on one side is an empty clause, in parentheses
    # too. These are rejected today and must stay so.
    result = license_result(
        tmp_path,
        caller_files(caller, spec, ">=1.0"),
        installed=[(SPEC_PACKAGE, SPEC_VERSION)],
    )

    assert result.status is not GateStatus.PASS, f"{caller} {shown(spec)}: {result}"


@pytest.mark.parametrize("caller", GREEN_CALLERS)
@pytest.mark.parametrize(
    ("spec", "recorded"),
    PARENTHESIZED,
    ids=[shown(spec) for spec, _ in PARENTHESIZED],
)
def test_blanks_around_a_real_clause_in_parentheses_stay_valid(
    tmp_path: Path, caller: str, spec: str, recorded: str
) -> None:
    # Control: spaces and tabs inside, before and after a parenthesized specifier that
    # holds a real clause are fine; the lock records the bare specifier.
    result = license_result(
        tmp_path,
        caller_files(caller, spec, recorded),
        installed=[(SPEC_PACKAGE, SPEC_VERSION)],
    )

    assert result.status is GateStatus.PASS, f"{caller} {shown(spec)}: {result}"
    assert result.findings == ()


EXTRA_SPECS = [
    "[x] ( >=1.0 )",
    "[x](\t>=1.0\t)",
    " [ x ] \t(\t>=1.0 )\t",
    "[x,y] (>=1.0)",
]


@pytest.mark.parametrize("spec", EXTRA_SPECS, ids=shown)
def test_blanks_around_a_real_clause_stay_valid_after_extras(
    tmp_path: Path, spec: str
) -> None:
    # Control: the same with extras between the name and the bracket, for the table where
    # the lock holds no edge to compare with. (A build requirement with extras is
    # covered below: since Y2 the lock must record the extras.)
    result = license_result(
        tmp_path,
        caller_files("constraint-dependencies", spec),
        installed=[(SPEC_PACKAGE, SPEC_VERSION)],
    )

    assert result.status is GateStatus.PASS, f"{shown(spec)}: {result}"
    assert result.findings == ()


def extras_recorded(files: dict[str, str]) -> dict[str, str]:
    """The lock also records extras x and y of SPEC_PACKAGE, each with a package."""
    lock = files["uv.lock"] + (
        "\n[package.optional-dependencies]\n"
        'x = [\n    { name = "extrax" },\n]\n'
        'y = [\n    { name = "extray" },\n]\n'
    )
    for name in ("extrax", "extray"):
        lock += (
            f'\n[[package]]\nname = "{name}"\nversion = "1.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        )
    return {**files, "uv.lock": lock}


@pytest.mark.parametrize("spec", EXTRA_SPECS, ids=shown)
def test_blanks_around_a_real_clause_stay_valid_after_extras_the_lock_records(
    tmp_path: Path, spec: str
) -> None:
    # Control for build-system.requires (Y2): the extras are recorded with edges, every
    # package behind them is installed and allowed, so only the blanks are in question.
    result = license_result(
        tmp_path,
        extras_recorded(caller_files("build-system.requires", spec)),
        installed=[(SPEC_PACKAGE, SPEC_VERSION), ("extrax", "1.0"), ("extray", "1.0")],
    )

    assert result.status is GateStatus.PASS, f"{shown(spec)}: {result}"
    assert result.findings == ()


@pytest.mark.parametrize("spec", EXTRA_SPECS, ids=shown)
def test_extras_the_lock_does_not_record_are_unresolved_not_malformed(
    tmp_path: Path, spec: str
) -> None:
    # Y2: the specifier is valid, so the only thing wrong is the missing record of the
    # extras (the same input with the extras recorded passes, see above).
    result = license_result(
        tmp_path,
        caller_files("build-system.requires", spec),
        installed=[(SPEC_PACKAGE, SPEC_VERSION)],
    )

    assert result.status is GateStatus.FAIL, f"{shown(spec)}: {result}"
    assert "license.unresolved" in [item.rule for item in result.findings]


@pytest.mark.parametrize("caller", ["build-system.requires", "constraint-dependencies"])
@pytest.mark.parametrize(
    "spec",
    ["[x] ()", "[x](\t)", "[x] ( \t )", " [ x ]\t(\t)\t", "[x,y] ( )"],
    ids=shown,
)
def test_blank_parentheses_after_extras_are_malformed(
    tmp_path: Path, caller: str, spec: str
) -> None:
    # Hole today for the forms with a tab (the space-only ones are rejected already).
    result = license_result(
        tmp_path, caller_files(caller, spec), installed=[(SPEC_PACKAGE, SPEC_VERSION)]
    )

    assert result.status is not GateStatus.PASS, f"{caller} {shown(spec)}: {result}"
