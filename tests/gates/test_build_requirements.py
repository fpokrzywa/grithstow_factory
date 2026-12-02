"""S0-1b T3: a build requirement passes only when its locked record satisfies the specifier.

[build-system].requires (and tool.uv.build-constraint-dependencies) name packages that
uv records with no dependency edge. Matching them by name alone lets a build that
requires version 2 receive a green decision from a record for version 1. The rule is:
the locked record's version must satisfy the whole specifier, and a specifier that cannot
be evaluated blocks. A miss is license.unresolved. The controls cover every operator the
gate must accept, so satisfied requirements stay green.

The build package is installed (MIT) through PYTHONPATH, so only the specifier decides.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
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
from grithstow.gates.models import GateResult, GateStatus

BUILD_PACKAGE = "zzbuilddemo"
RECORD_VERSION = "1.0"
ROOT_LOCK = (
    "version = 1\n"
    'requires-python = "==3.12.*"\n\n'
    "[[package]]\n"
    'name = "fixture"\n'
    'version = "0.0.1"\n'
    'source = { virtual = "." }\n\n'
    "[package.metadata]\n"
    "requires-dist = []\n\n"
    "[[package]]\n"
    f'name = "{BUILD_PACKAGE}"\n'
    f'version = "{RECORD_VERSION}"\n'
    'source = { registry = "https://pypi.org/simple" }\n'
)

# Requirements the gate must find unsatisfied by the locked record (1.0).
UNSATISFIED: tuple[str, ...] = (
    "==2.0",  # ==
    ">=2.0",  # >=
    "<1.0",  # <
    "!=1.0",  # !=
    "~=2.0",  # ~=
    ">=0.5,<0.9",  # the second clause of a whole specifier fails
    ">>1.0",  # not a comparison the gate can evaluate
)
# Requirements the locked record satisfies: the gate stays green.
SATISFIED: tuple[str, ...] = (
    "==1.0",
    ">=1.0",
    "<2.0",
    "~=1.0",
    "!=2.0",
    ">=0.5,<2.0",
    "",  # a bare name: any locked version satisfies it
)


def make_installed_dist(site: Path) -> None:
    dist = site / f"{BUILD_PACKAGE}-{RECORD_VERSION}.dist-info"
    dist.mkdir(parents=True)
    metadata = (
        f"Metadata-Version: 2.1\nName: {BUILD_PACKAGE}\n"
        f"Version: {RECORD_VERSION}\nLicense: MIT\n"
    )
    (dist / "METADATA").write_text(metadata, encoding="utf-8")


def commit_build_requirement(repo: Repo, specifier: str) -> None:
    requirement = f"{BUILD_PACKAGE}{specifier}"
    pyproject = (
        '[project]\nname = "fixture"\nversion = "0.0.1"\ndependencies = []\n\n'
        "[build-system]\n"
        f'requires = ["{requirement}"]\n'
        'build-backend = "setuptools.build_meta"\n'
    )
    commit_files(repo, {"pyproject.toml": pyproject, "uv.lock": ROOT_LOCK})


@pytest.mark.parametrize(
    "specifier", UNSATISFIED, ids=[s or "bare" for s in UNSATISFIED]
)
def test_a_build_requirement_the_record_does_not_satisfy_is_unresolved(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    specifier: str,
) -> None:
    # Hole today: the build table is matched by name only, so any record of the name
    # passes, and the installed MIT copy of version 1.0 makes the gate green.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"build-unsatisfied-{len(specifier)}")
    commit_build_requirement(repo, specifier)

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] != "pass", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.unresolved" in rules, f"specifier {specifier!r}: rules were {rules}"


@pytest.mark.parametrize("specifier", SATISFIED, ids=[s or "bare" for s in SATISFIED])
def test_a_build_requirement_the_record_satisfies_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    specifier: str,
) -> None:
    # Control: every operator the gate evaluates, and a whole specifier that holds,
    # leave the build requirement green.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"build-satisfied-{len(specifier)}")
    commit_build_requirement(repo, specifier)

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


# --- S0-1b U2: the record that satisfies a build requirement must be the installed one ---
# A record that is inactive on this platform (its marker excludes it, it is not installed)
# can still satisfy an unconditional build requirement, and a record of another version
# than the installed distribution can too. Both must be license.unresolved. Each case runs
# the license checker itself, with a reviewed MIT override for the inactive record, so the
# only thing that can say no is the build requirement.
Edges = Sequence[tuple[str, str | None]]  # (version, marker or None) of root edges


def excluded_marker() -> str:
    return f"sys_platform == '{other_platform()}'"


def make_dist_at(site: Path, version: str) -> None:
    dist = site / f"{BUILD_PACKAGE}-{version}.dist-info"
    dist.mkdir(parents=True)
    metadata = (
        f"Metadata-Version: 2.1\nName: {BUILD_PACKAGE}\n"
        f"Version: {version}\nLicense: MIT\n"
    )
    (dist / "METADATA").write_text(metadata, encoding="utf-8")


def override_factory(root: Path, versions: Sequence[str]) -> Path:
    """A factory root whose config/licenses.yaml reviews each version as MIT."""
    (root / "config").mkdir(parents=True)
    shutil.copyfile(DENYLIST_PATH, root / "config" / "denylist.yaml")
    overrides = "".join(
        reviewed_override(BUILD_PACKAGE, version) for version in versions
    )
    licenses = f"allowed:\n  - MIT\noverrides:\n{overrides}"
    (root / "config" / "licenses.yaml").write_text(licenses, encoding="utf-8")
    return root


def graph_files(
    edges: Edges, records: Sequence[str], build_spec: str
) -> dict[str, str]:
    """A project whose root reaches each edge's record, and a build requirement on it."""
    declared: list[str] = []
    metadata: list[str] = []
    root_edges: list[str] = []
    for version, marker in edges:
        tail = f"; {marker}" if marker else ""
        declared.append(f"{BUILD_PACKAGE}=={version}{tail}")
        extra = f', marker = "{marker}"' if marker else ""
        metadata.append(
            f'{{ name = "{BUILD_PACKAGE}", specifier = "=={version}"{extra} }}'
        )
        root_edges.append(
            f'    {{ name = "{BUILD_PACKAGE}", version = "{version}"{extra} }},'
        )
    lock = (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        "dependencies = [\n" + "\n".join(root_edges) + "\n]\n\n"
        "[package.metadata]\n"
        f"requires-dist = [{', '.join(metadata)}]\n\n"
    )
    for version in records:
        lock += (
            "[[package]]\n"
            f'name = "{BUILD_PACKAGE}"\n'
            f'version = "{version}"\n'
            'source = { registry = "https://pypi.org/simple" }\n\n'
        )
    pyproject = (
        pyproject_text(declared)
        + "\n[build-system]\n"
        + f'requires = ["{BUILD_PACKAGE}{build_spec}"]\n'
        + 'build-backend = "setuptools.build_meta"\n'
    )
    return {"pyproject.toml": pyproject, "uv.lock": pin_lock(lock)}


U2_CASES: tuple[tuple[str, Edges, tuple[str, ...], str | None, str], ...] = (
    # (case, root edges, lock records, installed version or None, build specifier)
    ("inactive-uninstalled", (("1.0", excluded_marker()),), ("1.0",), None, ">=1.0"),
    ("installed-other-version", (("2.0", None),), ("2.0",), "1.0", ">=2.0"),
    (
        "two-records-only-uninstalled-satisfies",
        (("1.0", None), ("2.0", excluded_marker())),
        ("1.0", "2.0"),
        "1.0",
        ">=2.0",
    ),
)


@pytest.mark.parametrize(
    ("case", "edges", "records", "installed", "spec"),
    U2_CASES,
    ids=[case for case, *_ in U2_CASES],
)
def test_a_build_requirement_needs_the_installed_record_that_satisfies_it(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
    case: str,
    edges: Edges,
    records: tuple[str, ...],
    installed: str | None,
    spec: str,
) -> None:
    # Hole today: the build table matches any locked record of the name, installed or not.
    repo = new_repo(f"build-installed-{case}")
    commit_files(repo, graph_files(edges, records, spec))
    versions = sorted({version for version, _ in edges} | set(records))
    site = tmp_path / "site"
    if installed is not None:
        make_dist_at(site, installed)
    factory = override_factory(tmp_path / "factory", versions)

    result = run_licenses(
        repo.path, factory, extra_metadata=str(site) if installed else ""
    )

    rules = [item.rule for item in result.findings]
    assert "license.unresolved" in rules, f"{case}: rules were {rules}"


def test_control_an_installed_record_equal_to_the_build_requirement_passes(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # Control: the installed distribution is the one record, and it satisfies the build
    # requirement; nothing is reported.
    repo = new_repo("build-installed-equal")
    commit_files(repo, graph_files((("1.0", None),), ("1.0",), ">=1.0"))
    site = tmp_path / "site"
    make_dist_at(site, "1.0")
    factory = override_factory(tmp_path / "factory", ["1.0"])

    result = run_licenses(repo.path, factory, extra_metadata=str(site))

    assert result.findings == (), result


# --- S0-1b U3: a build requirement's whole specifier is validated as written -------------
# Only whitespace around operators and commas is allowed. Whitespace inside a version,
# a leading or trailing comma and trailing words are malformed: license.unresolved, never
# an evaluation of a respelled specifier. Each case names a record whose version the
# respelled (space-stripped) form would accept, so today's gate passes it.
MALFORMED_SPECIFIERS: tuple[tuple[str, str, str], ...] = (
    # (case, specifier, installed and locked version)
    ("space-inside-version", "==1 0", "10"),
    ("space-inside-dotted-version", "== 1. 0", "1.0"),
    ("space-inside-second-clause", ">=1 ,<2 0", "10"),
    ("trailing-garbage", "==1.0 garbage", "1.0"),
    ("leading-comma", ",==1.0", "1.0"),
    ("trailing-comma", "==1.0,", "1.0"),
)


def commit_build_requirement_at(repo: Repo, specifier: str, version: str) -> None:
    pyproject = (
        '[project]\nname = "fixture"\nversion = "0.0.1"\ndependencies = []\n\n'
        "[build-system]\n"
        f'requires = ["{BUILD_PACKAGE}{specifier}"]\n'
        'build-backend = "setuptools.build_meta"\n'
    )
    lock = ROOT_LOCK.replace(f'version = "{RECORD_VERSION}"', f'version = "{version}"')
    commit_files(repo, {"pyproject.toml": pyproject, "uv.lock": lock})


@pytest.mark.parametrize(
    ("case", "specifier", "version"),
    MALFORMED_SPECIFIERS,
    ids=[case for case, _, _ in MALFORMED_SPECIFIERS],
)
def test_a_malformed_build_specifier_is_unresolved(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    case: str,
    specifier: str,
    version: str,
) -> None:
    # Hole today: the specifier is read with its internal whitespace removed.
    site = tmp_path / "site"
    make_dist_at(site, version)
    repo = new_repo(f"specifier-bad-{case}")
    commit_build_requirement_at(repo, specifier, version)

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.unresolved" in rules, f"{case}: rules were {rules}"


@pytest.mark.parametrize(
    "specifier",
    ["== 1.0", ">=1.0, <2.0"],
    ids=["space-after-operator", "space-after-comma"],
)
def test_control_spaces_around_operators_and_commas_pass(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    specifier: str,
) -> None:
    # Control: whitespace around an operator or a comma is allowed, and the clauses hold.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"specifier-spaced-{len(specifier)}")
    commit_build_requirement(repo, specifier)

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


# --- S0-1b V2: only a record that is active on this platform satisfies a build requirement
# The license decision calls a record inactive when every way to reach it passes a marker
# that is certainly false here (an edge marker, or the record's own resolution-markers).
# Such a record must not satisfy an unconditional build requirement, even when the
# installed distribution has its version. An active record that is the installed version
# and satisfies the requirement still does; uncertain markers (an extra) count as active.
# Each case runs the license checker in process, with every record reviewed as MIT, and
# looks for the build requirement's own finding (license.unresolved on pyproject.toml).
RESOLUTION_LINE = 'source = { registry = "https://pypi.org/simple" }\n'


def true_marker() -> str:
    return f"sys_platform == '{sys.platform}'"


def build_findings(result: GateResult) -> list[tuple[str, str | None]]:
    """(rule, path) of the findings about the build requirement, in pyproject.toml."""
    return [
        (item.rule, item.path)
        for item in result.findings
        if item.path == "pyproject.toml" and item.rule == "license.unresolved"
    ]


def v2_files(
    edges: Edges,
    records: Sequence[str],
    spec: str,
    record_markers: dict[str, str] | None = None,
) -> dict[str, str]:
    """graph_files, plus resolution-markers on the records named in `record_markers`."""
    files = graph_files(edges, records, spec)
    lock = files["uv.lock"]
    for version, marker in (record_markers or {}).items():
        old = f'version = "{version}"\n{RESOLUTION_LINE}'
        assert lock.count(old) == 1, version
        lock = lock.replace(old, f'{old}resolution-markers = ["{marker}"]\n')
    return {**files, "uv.lock": lock}


def extra_files(spec: str) -> dict[str, str]:
    """The build package is reached only through an optional dependency (an extra)."""
    pyproject = (
        '[project]\nname = "fixture"\nversion = "0.0.1"\ndependencies = []\n\n'
        f'[project.optional-dependencies]\nspeed = ["{BUILD_PACKAGE}==1.0"]\n\n'
        f'[build-system]\nrequires = ["{BUILD_PACKAGE}{spec}"]\n'
        'build-backend = "setuptools.build_meta"\n'
    )
    lock = (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n\n'
        "[package.optional-dependencies]\n"
        f'speed = [\n    {{ name = "{BUILD_PACKAGE}" }},\n]\n\n'
        "[package.metadata]\nrequires-dist = [\n"
        f'    {{ name = "{BUILD_PACKAGE}", marker = "extra == \'speed\'", '
        'specifier = "==1.0" },\n]\n'
        'provides-extras = ["speed"]\n\n'
        "[[package]]\n"
        f'name = "{BUILD_PACKAGE}"\n'
        'version = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    return {"pyproject.toml": pyproject, "uv.lock": lock}


V2Case = tuple[str, Edges, tuple[str, ...], dict[str, str], str, str]
# (case, root edges, lock records, resolution-markers by version, installed, spec)
V2_BLOCKED: tuple[V2Case, ...] = (
    (
        "only-record-inactive-by-edge-marker",
        (("1.0", excluded_marker()),),
        ("1.0",),
        {},
        "1.0",
        ">=1.0",
    ),
    (
        "only-record-inactive-exact-pin",
        (("1.0", excluded_marker()),),
        ("1.0",),
        {},
        "1.0",
        "==1.0",
    ),
    (
        "only-record-inactive-by-false-python-marker",
        (("1.0", "python_version < '3.0'"),),
        ("1.0",),
        {},
        "1.0",
        ">=1.0",
    ),
    (
        "only-record-inactive-by-resolution-markers",
        (("1.0", None),),
        ("1.0",),
        {"1.0": excluded_marker()},
        "1.0",
        ">=1.0",
    ),
    (
        "installed-is-the-inactive-satisfying-record",
        (("1.0", None), ("2.0", excluded_marker())),
        ("1.0", "2.0"),
        {},
        "2.0",
        ">=2.0",
    ),
    (
        "installed-is-the-record-ruled-out-by-resolution-markers",
        (("1.0", None), ("2.0", None)),
        ("1.0", "2.0"),
        {"2.0": excluded_marker()},
        "2.0",
        ">=2.0",
    ),
    (
        "active-record-installed-but-does-not-satisfy",
        (("1.0", None), ("2.0", excluded_marker())),
        ("1.0", "2.0"),
        {},
        "1.0",
        ">=2.0",
    ),
)
V2_PASSING: tuple[V2Case, ...] = (
    ("active-and-equal", (("1.0", None),), ("1.0",), {}, "1.0", ">=1.0"),
    (
        "active-by-true-edge-marker",
        (("1.0", true_marker()),),
        ("1.0",),
        {},
        "1.0",
        ">=1.0",
    ),
    (
        "active-by-uncertain-extra-marker",
        (("1.0", "extra == 'speed'"),),
        ("1.0",),
        {},
        "1.0",
        ">=1.0",
    ),
    (
        "active-by-true-resolution-markers",
        (("1.0", None),),
        ("1.0",),
        {"1.0": true_marker()},
        "1.0",
        ">=1.0",
    ),
    (
        "active-installed-record-beside-an-inactive-one",
        (("1.0", None), ("2.0", excluded_marker())),
        ("1.0", "2.0"),
        {},
        "1.0",
        ">=1.0",
    ),
)


@pytest.mark.parametrize(
    ("case", "edges", "records", "record_markers", "installed", "spec"),
    V2_BLOCKED,
    ids=[item[0] for item in V2_BLOCKED],
)
def test_an_inactive_record_never_satisfies_a_build_requirement(
    tmp_path: Path,
    case: str,
    edges: Edges,
    records: tuple[str, ...],
    record_markers: dict[str, str],
    installed: str,
    spec: str,
) -> None:
    # Hole today: the lookup keeps only each record's version, so an inactive record
    # whose version is the installed one satisfies the requirement.
    versions = sorted({version for version, _ in edges} | set(records))
    result = license_result(
        tmp_path,
        v2_files(edges, records, spec, record_markers),
        installed=[(BUILD_PACKAGE, installed)],
        reviewed=[(BUILD_PACKAGE, version) for version in versions],
    )

    assert build_findings(result), f"{case}: {result.findings}"


@pytest.mark.parametrize(
    ("case", "edges", "records", "record_markers", "installed", "spec"),
    V2_PASSING,
    ids=[item[0] for item in V2_PASSING],
)
def test_an_active_installed_record_that_satisfies_a_build_requirement_passes(
    tmp_path: Path,
    case: str,
    edges: Edges,
    records: tuple[str, ...],
    record_markers: dict[str, str],
    installed: str,
    spec: str,
) -> None:
    # Control: the active record is the installed version and satisfies the requirement.
    versions = sorted({version for version, _ in edges} | set(records))
    result = license_result(
        tmp_path,
        v2_files(edges, records, spec, record_markers),
        installed=[(BUILD_PACKAGE, installed)],
        reviewed=[(BUILD_PACKAGE, version) for version in versions],
    )

    assert build_findings(result) == [], f"{case}: {result.findings}"
    assert result.findings == (), f"{case}: {result.findings}"


def test_a_record_reached_only_through_an_extra_counts_as_active(
    tmp_path: Path,
) -> None:
    # Control: an extra is not known to be off, so the record is active (the same rule
    # the license decision uses) and the installed 1.0 satisfies the requirement.
    result = license_result(
        tmp_path, extra_files(">=1.0"), installed=[(BUILD_PACKAGE, "1.0")]
    )

    assert result.findings == (), result.findings


# --- S0-1b V3: a build requirement is judged by PEP 440, not by a plain-number reader ----
# Pre-release, epoch, local and wildcard versions are evaluated like any other, and a
# specifier that cannot be parsed blocks. The record and the installed distribution share
# the version in the second column; the first is the specifier after the package name.
BUILD_HOLDS: tuple[tuple[str, str], ...] = (
    (">=v1.0", "1.0"),
    ("==v1.0", "1.0"),
    ("==1.*", "1.5"),
    ("==1.0.*", "1.0"),
    ("==1.0.*", "1.0.3"),
    ("===1.0", "1.0"),
    ("== 1.0", "1.0"),
    (">= 0.5 , < 2.0", "1.0"),
    (">=0.5,<2.0", "1.0"),
    ("~=1.0", "1.4"),
    ("~=1.0.1", "1.0.5"),
    ("==1.0.0", "1.0"),
    ("==1.0", "1.0.0"),
    ("!=1.1", "1.0"),
    ("<2.0", "1.0"),
    (">=1.0", "1.0.post1"),
    ("==1.1rc1", "1.1rc1"),
    (">=1.0rc1", "1.1rc1"),
    (">=1.0rc1", "1.0"),
    ("<=1.1rc1", "1.1rc1"),
    ("==1!1.0", "1!1.0"),
    ("==1.0+local", "1.0+local"),
)
BUILD_BREAKS: tuple[tuple[str, str], ...] = (
    ("==2.*", "1.0"),
    ("~=1.1", "1.0"),
    ("~=1.0", "2.0"),
    ("===1.0.0", "1.0"),
    ("==1.1", "1.1rc1"),
    ("<1.1", "1.1rc1"),
    (">=1.2rc1", "1.1rc1"),
    ("!=1.0", "1.0"),
    ("==1.0+local", "1.0"),
    ("<1.0", "1.0"),
    (">1.0", "1.0"),
    ("==1.0.*", "1.1"),
    ("==2!1.0", "1!1.0"),
)


def build_verdict(tmp_path: Path, spec: str, version: str) -> GateResult:
    pyproject = (
        '[project]\nname = "fixture"\nversion = "0.0.1"\ndependencies = []\n\n'
        f"[build-system]\nrequires = [{json.dumps(BUILD_PACKAGE + spec)}]\n"
        'build-backend = "setuptools.build_meta"\n'
    )
    lock = ROOT_LOCK.replace(f'version = "{RECORD_VERSION}"', f'version = "{version}"')
    return license_result(
        tmp_path,
        {"pyproject.toml": pyproject, "uv.lock": lock},
        installed=[(BUILD_PACKAGE, version)],
    )


@pytest.mark.parametrize(
    ("spec", "version"), BUILD_HOLDS, ids=[f"{s}@{v}" for s, v in BUILD_HOLDS]
)
def test_a_build_requirement_the_version_satisfies_under_pep_440_passes(
    tmp_path: Path, spec: str, version: str
) -> None:
    # Hole today for the forms the plain-number reader cannot evaluate (v prefix,
    # wildcards, ===, pre-releases, epochs, local versions); control for the rest.
    result = build_verdict(tmp_path, spec, version)

    assert result.status is GateStatus.PASS, f"{spec}@{version}: {result.findings}"
    assert result.findings == ()


@pytest.mark.parametrize(
    ("spec", "version"), BUILD_BREAKS, ids=[f"{s}@{v}" for s, v in BUILD_BREAKS]
)
def test_a_build_requirement_the_version_breaks_under_pep_440_is_unresolved(
    tmp_path: Path, spec: str, version: str
) -> None:
    # Control: a valid specifier that the locked and installed version does not meet.
    result = build_verdict(tmp_path, spec, version)

    rules = [item.rule for item in result.findings]
    assert "license.unresolved" in rules, f"{spec}@{version}: rules were {rules}"


# --- S0-1b W1: a membership marker rules a record out, or keeps it in, like any other --
# An installed package whose only lock record is inactive by `sys_platform in 'win32'`
# (on a platform that is not win32) must not satisfy a build requirement; the same
# marker, true here, leaves the record active. The marker is on the root's edge or in the
# record's own resolution-markers. Run in process, every record reviewed as MIT, as the
# V2 cases above are.
def membership_markers() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    other = other_platform()
    inactive = [
        ("in-other-platform", f"sys_platform in '{other}'"),
        ("other-platform-in-variable", f"'{other}' in sys_platform"),
        ("not-in-both-names", "os_name not in 'posix nt'"),
        ("python-version-in-old-list", "python_version in '2.7 3.8'"),
        (
            "python-version-not-in-list-with-this",
            "python_version not in '3.11 3.12 3.13'",
        ),
        ("false-and-unknown", f"sys_platform in '{other}' and extra == 'speed'"),
    ]
    active = [
        ("in-this-platform", f"sys_platform in '{sys.platform}'"),
        ("this-platform-in-variable", f"'{sys.platform}' in sys_platform"),
        ("not-in-other-platform", f"sys_platform not in '{other}'"),
        ("true-or-unknown", f"sys_platform in '{sys.platform}' or extra == 'speed'"),
        ("unknown-membership", "platform_release in '5'"),
    ]
    return inactive, active


INACTIVE_MEMBERSHIP, ACTIVE_MEMBERSHIP = membership_markers()


@pytest.mark.parametrize("where", ["edge-marker", "resolution-markers"])
@pytest.mark.parametrize(
    ("case", "marker"),
    INACTIVE_MEMBERSHIP,
    ids=[case for case, _ in INACTIVE_MEMBERSHIP],
)
def test_a_record_inactive_by_a_membership_marker_never_satisfies_a_build_requirement(
    tmp_path: Path, where: str, case: str, marker: str
) -> None:
    # Hole today: in and not in are unknown to the marker reader, so the record counts as
    # active and the installed copy of it satisfies the requirement.
    if where == "edge-marker":
        files = v2_files((("1.0", marker),), ("1.0",), ">=1.0")
    else:
        files = v2_files((("1.0", None),), ("1.0",), ">=1.0", {"1.0": marker})

    result = license_result(
        tmp_path,
        files,
        installed=[(BUILD_PACKAGE, "1.0")],
        reviewed=[(BUILD_PACKAGE, "1.0")],
    )

    assert build_findings(result), f"{where} {case}: {result.findings}"


@pytest.mark.parametrize("where", ["edge-marker", "resolution-markers"])
@pytest.mark.parametrize(
    ("case", "marker"), ACTIVE_MEMBERSHIP, ids=[case for case, _ in ACTIVE_MEMBERSHIP]
)
def test_a_record_a_membership_marker_keeps_active_satisfies_a_build_requirement(
    tmp_path: Path, where: str, case: str, marker: str
) -> None:
    # Control: a membership marker that is true, or cannot be decided, leaves the record
    # active, so the installed copy satisfies the requirement and nothing is reported.
    if where == "edge-marker":
        files = v2_files((("1.0", marker),), ("1.0",), ">=1.0")
    else:
        files = v2_files((("1.0", None),), ("1.0",), ">=1.0", {"1.0": marker})

    result = license_result(
        tmp_path,
        files,
        installed=[(BUILD_PACKAGE, "1.0")],
        reviewed=[(BUILD_PACKAGE, "1.0")],
    )

    assert build_findings(result) == [], f"{where} {case}: {result.findings}"
    assert result.findings == (), f"{where} {case}: {result.findings}"
