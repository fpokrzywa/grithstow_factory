"""S0-1 R1: every declared requirement needs an edge and a record in uv.lock.

The manifest comparison alone is not enough: license checks walk the lock graph, so a
requirement that exists only in the manifest and in the root package's metadata (never
as a dependency edge, never as a package record) would receive no license check. The
gate must reconcile the two: every requirement declared in any table (dependencies,
extras, groups) has an edge from the root package and a package record, and the graph is
closed. Anything else is license.lock_stale or license.unresolved, and the gate is red.

The locked package is pyyaml: it is installed here with an allowed license, so a lock
that merely lists it passes the license check today. Only the graph checks can fail it.
"""

from __future__ import annotations

import platform
import sys
from collections.abc import Callable
from importlib import metadata
from pathlib import Path

import pytest
from repo_support import GateRun, Repo, gate_findings, gate_result
from s01_support import (
    commit_files,
    make_license_factory,
    other_platform,
    pyproject_text,
    write_dist,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import GateStatus

GRAPH_RULES = {"license.lock_stale", "license.unresolved"}
PACKAGE = "pyyaml"
PARENT = "packaging"  # installed too: a second locked package for the transitive case


def installed(name: str) -> str:
    return metadata.version(name)


def record(name: str, *, dependencies: str = "") -> str:
    edges = f"dependencies = [{dependencies}]\n" if dependencies else ""
    return (
        "\n[[package]]\n"
        f'name = "{name}"\n'
        f'version = "{installed(name)}"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        f"{edges}"
    )


def manifest(extra: str, dependencies: str = "") -> str:
    return (
        '[project]\nname = "fixture"\nversion = "0.0.1"\n'
        f"dependencies = [{dependencies}]\n{extra}"
    )


def lock(root_edges: str, metadata_text: str, records: str) -> str:
    return (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        f"{root_edges}\n"
        f"{metadata_text}"
        f"{records}"
    )


SPEC = '">=6.0"'
BASE_DEP = '"pyyaml>=6.0"'
BASE_EDGE = 'dependencies = [\n    { name = "pyyaml" },\n]\n'
BASE_META = (
    f'[package.metadata]\nrequires-dist = [{{ name = "pyyaml", specifier = {SPEC} }}]\n'
)
EXTRA_MANIFEST = '[project.optional-dependencies]\nspeed = ["pyyaml>=6.0"]\n'
EXTRA_EDGE = (
    '\n[package.optional-dependencies]\nspeed = [\n    { name = "pyyaml" },\n]\n'
)
EXTRA_META = (
    "[package.metadata]\n"
    "requires-dist = [\n"
    f'    {{ name = "pyyaml", marker = "extra == \'speed\'", specifier = {SPEC} }},\n'
    "]\n"
    'provides-extras = ["speed"]\n'
)
GROUP_MANIFEST = '\n[dependency-groups]\ndev = ["pyyaml>=6.0"]\n'
GROUP_EDGE = '\n[package.dev-dependencies]\ndev = [\n    { name = "pyyaml" },\n]\n'
GROUP_META = (
    "\n[package.metadata]\nrequires-dist = []\n\n"
    "[package.metadata.requires-dev]\n"
    f'dev = [{{ name = "pyyaml", specifier = {SPEC} }}]\n'
)


def files_for(case: str) -> dict[str, str]:
    """pyproject.toml and uv.lock for one case of the matrix."""
    pyyaml = record(PACKAGE)
    if case == "complete-all-tables":
        return {
            "pyproject.toml": manifest(EXTRA_MANIFEST + GROUP_MANIFEST, BASE_DEP),
            "uv.lock": lock(
                BASE_EDGE + EXTRA_EDGE + GROUP_EDGE,
                "[package.metadata]\n"
                "requires-dist = [\n"
                f'    {{ name = "pyyaml", specifier = {SPEC} }},\n'
                f'    {{ name = "pyyaml", marker = "extra == \'speed\'", '
                f"specifier = {SPEC} }},\n"
                "]\n"
                'provides-extras = ["speed"]\n\n'
                "[package.metadata.requires-dev]\n"
                f'dev = [{{ name = "pyyaml", specifier = {SPEC} }}]\n',
                pyyaml,
            ),
        }
    if case == "base-missing-edge":
        return {
            "pyproject.toml": manifest("", BASE_DEP),
            "uv.lock": lock("", BASE_META, pyyaml),
        }
    if case == "base-missing-record":
        return {
            "pyproject.toml": manifest("", BASE_DEP),
            "uv.lock": lock(BASE_EDGE, BASE_META, ""),
        }
    if case == "extra-missing-edge":
        return {
            "pyproject.toml": manifest(EXTRA_MANIFEST),
            "uv.lock": lock("", EXTRA_META, pyyaml),
        }
    if case == "extra-missing-record":
        return {
            "pyproject.toml": manifest(EXTRA_MANIFEST),
            "uv.lock": lock(EXTRA_EDGE, EXTRA_META, ""),
        }
    if case == "group-missing-edge":
        return {
            "pyproject.toml": manifest(GROUP_MANIFEST),
            "uv.lock": lock("", GROUP_META, pyyaml),
        }
    if case == "group-missing-record":
        return {
            "pyproject.toml": manifest(GROUP_MANIFEST),
            "uv.lock": lock(GROUP_EDGE, GROUP_META, ""),
        }
    if case == "transitive-missing-record":
        # pyyaml is fine, but it depends on a package the lock has no record for.
        return {
            "pyproject.toml": manifest("", BASE_DEP),
            "uv.lock": lock(
                BASE_EDGE,
                BASE_META,
                record(PACKAGE, dependencies=f'{{ name = "{PARENT}" }}'),
            ),
        }
    if case == "transitive-complete":
        return {
            "pyproject.toml": manifest("", BASE_DEP),
            "uv.lock": lock(
                BASE_EDGE,
                BASE_META,
                record(PACKAGE, dependencies=f'{{ name = "{PARENT}" }}')
                + record(PARENT),
            ),
        }
    raise AssertionError(case)


BROKEN = (
    "base-missing-edge",
    "base-missing-record",
    "extra-missing-edge",
    "extra-missing-record",
    "group-missing-edge",
    "group-missing-record",
    "transitive-missing-record",
)
WHOLE = ("complete-all-tables", "transitive-complete")


@pytest.mark.parametrize("case", BROKEN)
def test_a_requirement_without_an_edge_or_a_record_is_red(
    case: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo(f"graph-{case}")
    commit_files(repo, files_for(case))

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert result.returncode != 0, result.output
    assert result.report["passed"] is False
    assert gate_result(result.report, "licenses")["status"] == "fail", result.output
    rules = {item["rule"] for item in gate_findings(result.report, "licenses")}
    assert rules & GRAPH_RULES, f"expected one of {sorted(GRAPH_RULES)}, got {rules}"


@pytest.mark.parametrize("case", WHOLE)
def test_a_closed_lock_with_every_edge_and_record_passes(
    case: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo(f"graph-{case}")
    commit_files(repo, files_for(case))

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


def test_a_package_reached_only_through_another_package_still_gets_a_decision(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Control: the transitive package is neither installed nor reviewed. It must be
    # reported (today and after the fix), never skipped because no root edge names it.
    ghost = "zz-ghost-transitive"
    ghost_record = (
        f'\n[[package]]\nname = "{ghost}"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    repo = new_repo("graph-transitive-decision")
    commit_files(
        repo,
        {
            "pyproject.toml": manifest("", BASE_DEP),
            "uv.lock": lock(
                BASE_EDGE,
                BASE_META,
                record(PACKAGE, dependencies=f'{{ name = "{ghost}" }}') + ghost_record,
            ),
        },
    )

    result = run_gates(repo.path, only=["licenses"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "fail", result.output
    rules = {item["rule"] for item in gate_findings(result.report, "licenses")}
    assert "license.not_installed" in rules, rules


# --- S0-1b W1 amendment: a Requires-Dist whose marker cannot be decided needs an edge -----
# The installed package's own Requires-Dist (its METADATA) must be matched by edges of its
# record in uv.lock. A requirement that is readable needs an edge unless its marker is
# certainly False here: a marker that is true, absent, or cannot be decided here (an
# unknown variable such as platform_release, or a literal with a backslash, which uv and
# packaging may read differently) needs one. With the edge the gate passes; without it
# the finding is license.unresolved. Run in process, both packages installed (MIT).
EDGE_PARENT = "zzedgeparent"
EDGE_CHILD = "zzedgechild"


def edge_verdict(
    workdir: Path,
    marker: str | None,
    *,
    with_edge: bool,
    raw: str | None = None,
    extra: str | None = None,
) -> tuple[GateStatus, list[str]]:
    tree, site = workdir / "tree", workdir / "site"
    tree.mkdir(parents=True)
    site.mkdir()
    write_dist(site, EDGE_CHILD, "1.0")
    write_dist(site, EDGE_PARENT, "1.0")
    metadata_file = site / f"{EDGE_PARENT}-1.0.dist-info" / "METADATA"
    requirement = f"{EDGE_CHILD}>=1" + (f"; {marker}" if marker is not None else "")
    if raw is not None:  # the whole header value, folds and all
        requirement = raw
    with metadata_file.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"Requires-Dist: {requirement}\n")
    extra_edge = f', extra = ["{extra}"]' if extra else ""
    extra_meta = f', extras = ["{extra}"]' if extra else ""
    named = f"{EDGE_PARENT}[{extra}]" if extra else EDGE_PARENT
    # uv records an extra on an edge only if it adds a dependency: the extra adds another
    # package (installed, MIT), never the child the requirement names.
    extra_table = extra_record = ""
    if extra:
        write_dist(site, "zzedgeextra", "1.0")
        extra_table = (
            f"\n[package.optional-dependencies]\n{extra} = [\n"
            f'    {{ name = "zzedgeextra" }},\n]\n'
        )
        extra_record = (
            '\n[[package]]\nname = "zzedgeextra"\nversion = "1.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        )
    child_edge = f'dependencies = [\n    {{ name = "{EDGE_CHILD}" }},\n]\n'
    child_record = (
        f'\n[[package]]\nname = "{EDGE_CHILD}"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    lock_text = (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        f'dependencies = [\n    {{ name = "{EDGE_PARENT}"{extra_edge} }},\n]\n\n'
        "[package.metadata]\n"
        f'requires-dist = [{{ name = "{EDGE_PARENT}"{extra_meta}, specifier = "==1.0" }}]\n\n'
        "[[package]]\n"
        f'name = "{EDGE_PARENT}"\n'
        'version = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        + (child_edge if with_edge else "")
        + extra_table
        + (child_record if with_edge else "")
        + extra_record
    )
    (tree / "pyproject.toml").write_text(
        pyproject_text([f"{named}==1.0"]), encoding="utf-8"
    )
    (tree / "uv.lock").write_text(lock_text, encoding="utf-8")
    factory = make_license_factory(workdir / "factory")
    result = run_licenses(tree, factory, extra_metadata=str(site))
    return result.status, [item.rule for item in result.findings]


def edge_markers() -> tuple[list[tuple[str, str | None]], list[tuple[str, str]]]:
    other = other_platform()
    needing: list[tuple[str, str | None]] = [
        ("no-marker", None),
        ("unknown-variable", "platform_release >= '5'"),
        ("unknown-variable-membership", "platform_release in '5.1 6.2'"),
        (
            "unknown-variable-or-false",
            f"platform_release == '5' or sys_platform == '{other}'",
        ),
        ("backslash-literal-equal", "sys_platform == 'win\\32'"),
        ("backslash-literal-not-equal", "sys_platform != 'win\\32'"),
        ("true-here", f"sys_platform == '{sys.platform}'"),
        (
            "true-or-unknown",
            f"sys_platform == '{sys.platform}' or platform_release == '5'",
        ),
        ("pre-release-literal", "python_full_version >= '3.12.0rc1'"),
    ]
    excluded = [
        ("false-here", f"sys_platform == '{other}'"),
        ("false-membership", f"sys_platform in '{other}'"),
        ("false-and-unknown", f"sys_platform == '{other}' and platform_release == '5'"),
    ]
    return needing, excluded


EDGE_NEEDING, EDGE_EXCLUDED = edge_markers()


@pytest.mark.parametrize(
    ("case", "marker"), EDGE_NEEDING, ids=[case for case, _ in EDGE_NEEDING]
)
def test_a_requirement_that_may_apply_needs_an_edge_in_the_lock(
    tmp_path: Path, case: str, marker: str | None
) -> None:
    # Without the edge: license.unresolved, unless the marker is certainly False.
    status, rules = edge_verdict(tmp_path, marker, with_edge=False)

    assert status is not GateStatus.PASS, f"{case}: {rules}"
    assert "license.unresolved" in rules, f"{case}: rules were {rules}"


@pytest.mark.parametrize(
    ("case", "marker"), EDGE_NEEDING, ids=[case for case, _ in EDGE_NEEDING]
)
def test_a_requirement_that_may_apply_passes_with_its_edge(
    tmp_path: Path, case: str, marker: str | None
) -> None:
    # Control: the same requirement with its edge and record is green.
    status, rules = edge_verdict(tmp_path, marker, with_edge=True)

    assert status is GateStatus.PASS, f"{case}: rules were {rules}"
    assert rules == []


@pytest.mark.parametrize(
    ("case", "marker"), EDGE_EXCLUDED, ids=[case for case, _ in EDGE_EXCLUDED]
)
def test_a_requirement_whose_marker_is_certainly_false_needs_no_edge(
    tmp_path: Path, case: str, marker: str
) -> None:
    # Control: the one case where the edge may be missing.
    status, rules = edge_verdict(tmp_path, marker, with_edge=False)

    assert status is GateStatus.PASS, f"{case}: rules were {rules}"
    assert rules == []


# --- adversarial review: folded headers and compound markers with a backslash -----------
# METADATA may fold a header (a newline followed by blanks or a tab, also blank-only
# lines): the requirement is still one line. A marker whose answer is certainly False
# needs no edge; a true one, or one that cannot be decided here, needs one. A literal
# holding a backslash cannot be decided (uv and packaging may read it differently), so
# `a or <backslash atom>` is true when `a` is, `a and <backslash atom>` is False when `a`
# is, and `true and <backslash atom>` is not certain. In METADATA the literal may hold two
# backslashes (as it is escaped in a TOML-like text) or one.
def folded_requirements() -> list[tuple[str, str, bool]]:
    other, here = other_platform(), sys.platform
    child = EDGE_CHILD
    return [
        ("after-semicolon-extra", f'{child}>=1 ;\n    extra == "x"', False),
        ("after-semicolon-blank-line", f'{child}>=1 ;\n    \n    extra == "x"', False),
        ("after-semicolon-tab", f'{child}>=1 ;\n\textra == "x"', False),
        ("before-semicolon", f'{child}>=1\n ; extra == "x"', False),
        ("before-semicolon-tab", f'{child}>=1\n\t; extra == "x"', False),
        ("inside-marker-false", f'{child}>=1; sys_platform ==\n "{other}"', False),
        ("inside-marker-false-tab", f'{child}>=1; sys_platform\n\t== "{other}"', False),
        ("between-name-and-spec", f'{child}\n >=1; sys_platform == "{other}"', False),
        (
            "before-and",
            f'{child}>=1 ;\n sys_platform == "{other}"\n and platform_release == "5"',
            False,
        ),
        ("inside-marker-true", f'{child}>=1; sys_platform ==\n "{here}"', True),
        ("inside-marker-true-tab", f'{child}>=1; sys_platform\n\t== "{here}"', True),
        (
            "after-semicolon-undecidable",
            f'{child}>=1 ;\n  platform_release >= "5"',
            True,
        ),
        (
            "before-or-true",
            f'{child}>=1 ;\n sys_platform == "{here}"\n or extra == "x"',
            True,
        ),
        ("no-marker-folded-spec", f"{child}\n >=1", True),
    ]


FOLDED = folded_requirements()


@pytest.mark.parametrize(
    ("case", "raw", "needs_edge"), FOLDED, ids=[case for case, _, _ in FOLDED]
)
def test_a_folded_requires_dist_is_read_as_one_line(
    tmp_path: Path, case: str, raw: str, needs_edge: bool
) -> None:
    # Without the edge: unresolved exactly when the requirement may apply here.
    status, rules = edge_verdict(tmp_path, None, with_edge=False, raw=raw)

    if needs_edge:
        assert status is not GateStatus.PASS, f"{case}: {rules}"
        assert "license.unresolved" in rules, f"{case}: rules were {rules}"
    else:
        assert status is GateStatus.PASS, f"{case}: rules were {rules}"
        assert rules == []


@pytest.mark.parametrize(
    ("case", "raw", "needs_edge"), FOLDED, ids=[case for case, _, _ in FOLDED]
)
def test_a_folded_requires_dist_passes_with_its_edge(
    tmp_path: Path, case: str, raw: str, needs_edge: bool
) -> None:
    # Control: the edge and record are there, so every spelling is green.
    status, rules = edge_verdict(tmp_path, None, with_edge=True, raw=raw)

    assert status is GateStatus.PASS, f"{case} (needs edge: {needs_edge}): {rules}"


BACKSLASHES = {"two": "\\\\", "one": "\\"}
COMPOUND_BACKSLASH: tuple[tuple[str, str, bool], ...] = (
    ("or-true", 'python_version >= "3" or os_name == "a{b}b"', True),
    ("or-true-flipped", 'os_name == "a{b}b" or python_version >= "3"', True),
    ("and-false", 'python_version < "3" and os_name == "a{b}b"', False),
    ("and-false-flipped", 'os_name == "a{b}b" and python_version < "3"', False),
    ("and-undecidable", 'python_version >= "3" and os_name != "a{b}b"', True),
    ("and-undecidable-flipped", 'os_name != "a{b}b" and python_version >= "3"', True),
    ("or-undecidable", 'python_version < "3" or os_name == "a{b}b"', True),
)


@pytest.mark.parametrize("slashes", list(BACKSLASHES))
@pytest.mark.parametrize(
    ("case", "template", "needs_edge"),
    COMPOUND_BACKSLASH,
    ids=[case for case, _, _ in COMPOUND_BACKSLASH],
)
def test_a_compound_marker_with_a_backslash_literal_needs_an_edge_unless_false(
    tmp_path: Path, case: str, template: str, needs_edge: bool, slashes: str
) -> None:
    marker = template.format(b=BACKSLASHES[slashes])

    status, rules = edge_verdict(tmp_path, marker, with_edge=False)

    if needs_edge:
        assert status is not GateStatus.PASS, f"{marker}: {rules}"
        assert "license.unresolved" in rules, f"{marker}: rules were {rules}"
    else:
        assert status is GateStatus.PASS, f"{marker}: rules were {rules}"
        assert rules == []


# --- a version marker is certain where every reading of the version agrees ----------------
# coverage's own Requires-Dist (tomli; python_full_version <= "3.11.0a6" and extra ==
# "toml") is certainly False on any 3.12: the comparison agrees however the pre-release is
# read, so no edge is needed even with the toml extra requested. A post-release of the
# running release is not decidable (as written it is above the interpreter, as a release
# it is equal): without an edge the finding is license.unresolved.
def toml_bound() -> str:
    return f'{EDGE_CHILD}; python_full_version <= "3.11.0a6" and extra == "toml"'


def post_release_bound() -> str:
    return f'{EDGE_CHILD}; python_full_version >= "{platform.python_version()}.post1"'


def test_a_pre_release_bound_that_every_reading_rules_out_needs_no_edge(
    tmp_path: Path,
) -> None:
    status, rules = edge_verdict(
        tmp_path, None, with_edge=False, raw=toml_bound(), extra="toml"
    )

    assert status is GateStatus.PASS, f"rules were {rules}"
    assert rules == []


def test_the_same_requirement_passes_with_its_edge_too(tmp_path: Path) -> None:
    # Control: with the edge and record it is green as well.
    status, rules = edge_verdict(
        tmp_path, None, with_edge=True, raw=toml_bound(), extra="toml"
    )

    assert status is GateStatus.PASS, f"rules were {rules}"


def test_a_post_release_of_the_running_release_needs_an_edge(tmp_path: Path) -> None:
    status, rules = edge_verdict(
        tmp_path, None, with_edge=False, raw=post_release_bound()
    )

    assert status is not GateStatus.PASS, rules
    assert "license.unresolved" in rules, f"rules were {rules}"


def test_a_post_release_of_the_running_release_passes_with_its_edge(
    tmp_path: Path,
) -> None:
    status, rules = edge_verdict(
        tmp_path, None, with_edge=True, raw=post_release_bound()
    )

    assert status is GateStatus.PASS, f"rules were {rules}"
