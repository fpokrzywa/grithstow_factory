"""S0-8 criterion E (Y2 of S0-1b): a build requirement with extras.

backend[assets]==1.0 in [build-system].requires makes an isolated build install the
packages of the extra. The licenses gate must either find uv.lock's record of the backend
with that extra, edges for its packages, a record for each of them that is active here,
installed and allowed, or block with license.unresolved. A non-commercial package behind
the extra blocks naming license.non_commercial. The same requirement without extras is
unchanged. Extras brought in through a dependency group, and edges behind a marker that
depends on the Python version, are covered.

Everything runs in process on made-up packages with hand-made installed metadata.
Assumptions: s08_support.py (G8: rules are named as the contract names them).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from s01_support import make_license_factory, other_platform, write_dist
from s08_support import (
    LOCK_HEAD,
    edge_text,
    licenses_verdict,
    non_commercial_license,
    package_record,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import GateResult, GateStatus

BACKEND = "backend"
ASSETS = "assetpkg"
FONTS = "fontpkg"
EdgeList = Sequence[tuple[str, str | None]]


@dataclass(frozen=True)
class Project:
    build: str
    runtime_extras: Sequence[str] = ()
    in_group: bool = False
    table: Mapping[str, EdgeList] = field(default_factory=lambda: dict[str, EdgeList]())
    records: Sequence[str] = ()
    installed: Mapping[str, str] | None = None  # name -> license; None: all MIT


def manifest(project: Project) -> str:
    extras = ",".join(project.runtime_extras)
    named = f"{BACKEND}[{extras}]==1.0" if extras else f"{BACKEND}==1.0"
    requirement = json.dumps(named)
    runtime = "[]" if project.in_group else f"[{requirement}]"
    groups = (
        f"\n[dependency-groups]\ndev = [{requirement}]\n" if project.in_group else ""
    )
    return (
        '[project]\nname = "fixture"\nversion = "0.0.1"\n'
        f"dependencies = {runtime}\n{groups}\n"
        f"[build-system]\nrequires = [{json.dumps(project.build)}]\n"
        'build-backend = "setuptools.build_meta"\n'
    )


def lock(project: Project) -> str:
    edge = edge_text(BACKEND, extras=project.runtime_extras)
    named = ""
    if project.runtime_extras:
        named = f"extras = {json.dumps(list(project.runtime_extras))}, "
    meta = f'{{ name = "{BACKEND}", {named}specifier = "==1.0" }}'
    if project.in_group:
        root = (
            '[[package]]\nname = "fixture"\nversion = "0.0.1"\n'
            'source = { virtual = "." }\n\n'
            f"[package.dev-dependencies]\ndev = [\n    {edge},\n]\n\n"
            "[package.metadata]\nrequires-dist = []\n\n"
            f"[package.metadata.requires-dev]\ndev = [{meta}]\n"
        )
    else:
        root = (
            '[[package]]\nname = "fixture"\nversion = "0.0.1"\n'
            'source = { virtual = "." }\n'
            f"dependencies = [\n    {edge},\n]\n\n"
            f"[package.metadata]\nrequires-dist = [{meta}]\n"
        )
    extras = {
        name: [edge_text(item, marker=marker) for item, marker in edges]
        for name, edges in project.table.items()
    }
    backend = package_record(BACKEND, extras=extras or None)
    others = "".join("\n" + package_record(name) for name in project.records)
    return f"{LOCK_HEAD}{root}\n{backend}{others}"


def verdict(tmp_path: Path, project: Project) -> GateResult:
    names = [BACKEND, *project.records]
    dists = project.installed or dict.fromkeys(names, "MIT")
    files = {"pyproject.toml": manifest(project), "uv.lock": lock(project)}
    return licenses_verdict(tmp_path, files, dists)


def rules(result: GateResult) -> list[str]:
    return [found.rule for found in result.findings]


ASSETS_ONLY: Mapping[str, EdgeList] = {"assets": [(ASSETS, None)]}
BOTH: Mapping[str, EdgeList] = {"assets": [(ASSETS, None)], "fonts": [(FONTS, None)]}
WRONG_PLATFORM = f"sys_platform == '{other_platform()}'"
BUILD_ASSETS = f"{BACKEND}[assets]==1.0"

BLOCKED: tuple[tuple[str, Project], ...] = (
    (
        "record-has-no-extra",
        Project(build=BUILD_ASSETS),
    ),
    (
        "record-has-another-extra",
        Project(
            build=f"{BACKEND}[fonts]==1.0",
            runtime_extras=("assets",),
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
    (
        "second-extra-missing",
        Project(
            build=f"{BACKEND}[assets,fonts]==1.0",
            runtime_extras=("assets",),
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
    (
        "edge-without-a-record",
        Project(
            build=BUILD_ASSETS,
            runtime_extras=("assets",),
            table={"assets": [("ghostpkg", None)]},
        ),
    ),
    (
        "edge-inactive-on-this-platform",
        Project(
            build=BUILD_ASSETS,
            runtime_extras=("assets",),
            table={"assets": [(ASSETS, WRONG_PLATFORM)]},
            records=(ASSETS,),
        ),
    ),
    (
        "edge-inactive-for-every-python",
        Project(
            build=BUILD_ASSETS,
            runtime_extras=("assets",),
            table={"assets": [(ASSETS, "python_full_version < '3.0'")]},
            records=(ASSETS,),
        ),
    ),
    (
        "version-not-met-with-extras",
        Project(
            build=f"{BACKEND}[assets]==2.0",
            runtime_extras=("assets",),
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
)


@pytest.mark.parametrize("project", [pytest.param(p, id=i) for i, p in BLOCKED])
def test_a_build_requirement_whose_extra_is_not_fully_recorded_is_unresolved(
    tmp_path: Path, project: Project
) -> None:
    result = verdict(tmp_path, project)

    assert result.status is GateStatus.FAIL, result
    assert "license.unresolved" in rules(result), rules(result)


def test_a_package_behind_the_extra_that_is_not_installed_blocks(
    tmp_path: Path,
) -> None:
    project = Project(
        build=BUILD_ASSETS,
        runtime_extras=("assets",),
        table=ASSETS_ONLY,
        records=(ASSETS,),
        installed={BACKEND: "MIT"},
    )
    result = verdict(tmp_path, project)

    assert result.status is GateStatus.FAIL, result
    assert "license.not_installed" in rules(result), rules(result)


def test_a_non_commercial_package_behind_the_extra_blocks_naming_the_rule(
    tmp_path: Path,
) -> None:
    project = Project(
        build=BUILD_ASSETS,
        runtime_extras=("assets",),
        table=ASSETS_ONLY,
        records=(ASSETS,),
        installed={BACKEND: "MIT", ASSETS: non_commercial_license()},
    )
    result = verdict(tmp_path, project)

    assert result.status is GateStatus.FAIL, result
    assert "license.non_commercial" in rules(result), rules(result)


PASSING: tuple[tuple[str, Project], ...] = (
    (
        "extra-recorded-with-edges-and-records",
        Project(
            build=BUILD_ASSETS,
            runtime_extras=("assets",),
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
    (
        "edge-behind-a-python-marker-that-holds",
        Project(
            build=BUILD_ASSETS,
            runtime_extras=("assets",),
            table={"assets": [(ASSETS, "python_full_version >= '3.12'")]},
            records=(ASSETS,),
        ),
    ),
    (
        "extra-spelled-with-capitals",
        Project(
            build=f"{BACKEND}[Assets]==1.0",
            runtime_extras=("assets",),
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
    (
        "two-extras-both-recorded",
        Project(
            build=f"{BACKEND}[assets,fonts]==1.0",
            runtime_extras=("assets", "fonts"),
            table=BOTH,
            records=(ASSETS, FONTS),
        ),
    ),
    (
        "extra-recorded-through-a-dependency-group",
        Project(
            build=BUILD_ASSETS,
            runtime_extras=("assets",),
            in_group=True,
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
    (
        "no-extras-requested-and-none-recorded",
        Project(build=f"{BACKEND}==1.0"),
    ),
    (
        "no-extras-requested-though-the-record-has-them",
        Project(
            build=f"{BACKEND}==1.0",
            runtime_extras=("assets",),
            table=ASSETS_ONLY,
            records=(ASSETS,),
        ),
    ),
)


@pytest.mark.parametrize("project", [pytest.param(p, id=i) for i, p in PASSING])
def test_a_build_requirement_with_a_fully_recorded_extra_passes(
    tmp_path: Path, project: Project
) -> None:
    result = verdict(tmp_path, project)

    assert result.status is GateStatus.PASS, (result.status, rules(result))
    assert result.findings == ()


def test_a_group_that_asks_for_an_extra_the_record_lacks_is_unresolved(
    tmp_path: Path,
) -> None:
    project = Project(
        build=BUILD_ASSETS, runtime_extras=("assets",), in_group=True, table={}
    )
    result = verdict(tmp_path, project)

    assert result.status is GateStatus.FAIL, result
    assert "license.unresolved" in rules(result), rules(result)


# --- an extra only the build asks for: what the installed package requires --------------
#
# uv.lock lists the packages of an extra under the record of the backend, but only for the
# extras the runtime graph asked for. When just [build-system].requires asks for [assets],
# the lock says nothing about what that extra installs, so the licenses gate has to read the
# Requires-Dist lines of the installed backend and check each package they name for that
# extra, the same way it checks the packages of any other edge.

NONCOMMERCIAL = "ncpkg"
BUILD_ONLY_RECORDS = (ASSETS,)
BLOCKING_RULES = {"license.unresolved", "license.non_commercial"}


def requires_line(name: str, *conditions: str) -> str:
    return f"Requires-Dist: {name}; {' and '.join(conditions)}"


def write_backend(site: Path, requires: Sequence[str], license_text: str) -> None:
    dist = site / f"{BACKEND}-1.0.dist-info"
    dist.mkdir(parents=True)
    head = f"Metadata-Version: 2.1\nName: {BACKEND}\nVersion: 1.0\n"
    body = "".join(f"{line}\n" for line in requires)
    (dist / "METADATA").write_text(
        f"{head}License: {license_text}\n{body}", encoding="utf-8"
    )


def installed_verdict(
    tmp_path: Path,
    project: Project,
    requires: Sequence[str],
    licenses: Mapping[str, str],
) -> GateResult:
    """The gate on `project`, with a backend whose METADATA has these Requires-Dist lines.

    `licenses` maps the other installed packages to their license; the backend is MIT.
    """
    tree, site = tmp_path / "tree", tmp_path / "site"
    tree.mkdir()
    site.mkdir()
    (tree / "pyproject.toml").write_bytes(manifest(project).encode("utf-8"))
    (tree / "uv.lock").write_bytes(lock(project).encode("utf-8"))
    write_backend(site, requires, "MIT")
    for name, license_text in licenses.items():
        write_dist(site, name, "1.0", license_text)
    root = make_license_factory(tmp_path / "factory")
    return run_licenses(tree, root, extra_metadata=str(site))


def build_only(
    extra: str = "assets", table: Mapping[str, EdgeList] | None = None
) -> Project:
    return Project(
        build=f"{BACKEND}[{extra}]==1.0",
        table=table if table is not None else ASSETS_ONLY,
        records=BUILD_ONLY_RECORDS,
    )


def hidden_licenses() -> dict[str, str]:
    return {ASSETS: "MIT", NONCOMMERCIAL: non_commercial_license()}


HIDDEN_BY_THE_BUILD: tuple[tuple[str, Project, Sequence[str]], ...] = (
    (
        "build-asks-the-extra-the-runtime-does-not",
        build_only(),
        [
            requires_line(ASSETS, "extra == 'assets'"),
            requires_line(NONCOMMERCIAL, "extra == 'assets'"),
        ],
    ),
    (
        "extra-spelled-differently-in-build-lock-and-metadata",
        build_only("Assets_X", {"assets-x": [(ASSETS, None)]}),
        [
            requires_line(ASSETS, "extra == 'assets.x'"),
            requires_line(NONCOMMERCIAL, "extra == 'Assets_X'"),
        ],
    ),
    (
        "marker-on-the-line-holds-on-this-platform",
        build_only(),
        [
            requires_line(ASSETS, "extra == 'assets'"),
            requires_line(
                NONCOMMERCIAL,
                "extra == 'assets'",
                f"sys_platform != '{other_platform()}'",
            ),
        ],
    ),
)


@pytest.mark.parametrize(
    ("project", "requires"),
    [pytest.param(p, r, id=i) for i, p, r in HIDDEN_BY_THE_BUILD],
)
def test_a_package_the_installed_backend_adds_for_a_build_only_extra_blocks(
    tmp_path: Path, project: Project, requires: Sequence[str]
) -> None:
    result = installed_verdict(tmp_path, project, requires, hidden_licenses())

    assert result.status is GateStatus.FAIL, (result.status, rules(result))
    assert BLOCKING_RULES & set(rules(result)), rules(result)


def test_a_package_behind_a_build_only_extra_that_is_not_installed_blocks(
    tmp_path: Path,
) -> None:
    requires = [
        requires_line(ASSETS, "extra == 'assets'"),
        requires_line(NONCOMMERCIAL, "extra == 'assets'"),
    ]
    result = installed_verdict(tmp_path, build_only(), requires, {ASSETS: "MIT"})

    assert result.status is GateStatus.FAIL, (result.status, rules(result))
    assert {"license.unresolved", "license.not_installed"} & set(rules(result)), rules(
        result
    )


def test_the_same_package_behind_an_extra_the_runtime_asks_for_blocks_today_too(
    tmp_path: Path,
) -> None:
    project = Project(
        build=BUILD_ASSETS,
        runtime_extras=("assets",),
        table=ASSETS_ONLY,
        records=BUILD_ONLY_RECORDS,
    )
    requires = [
        requires_line(ASSETS, "extra == 'assets'"),
        requires_line(NONCOMMERCIAL, "extra == 'assets'"),
    ]
    result = installed_verdict(tmp_path, project, requires, hidden_licenses())

    assert result.status is GateStatus.FAIL, (result.status, rules(result))
    assert BLOCKING_RULES & set(rules(result)), rules(result)


UNHIDDEN: tuple[tuple[str, Project, Sequence[str]], ...] = (
    (
        "the-extra-installs-nothing-more-than-the-lock-says",
        build_only(),
        [requires_line(ASSETS, "extra == 'assets'")],
    ),
    (
        "the-package-is-behind-an-extra-the-build-does-not-ask-for",
        build_only(),
        [
            requires_line(ASSETS, "extra == 'assets'"),
            requires_line(NONCOMMERCIAL, "extra == 'fonts'"),
        ],
    ),
    (
        "the-package-is-behind-a-differently-spelled-other-extra",
        build_only("Assets_X", {"assets-x": [(ASSETS, None)]}),
        [
            requires_line(ASSETS, "extra == 'assets_x'"),
            requires_line(NONCOMMERCIAL, "extra == 'assets'"),
        ],
    ),
    (
        "the-marker-on-the-line-is-false-on-this-platform",
        build_only(),
        [
            requires_line(ASSETS, "extra == 'assets'"),
            requires_line(
                NONCOMMERCIAL,
                "extra == 'assets'",
                f"sys_platform == '{other_platform()}'",
            ),
        ],
    ),
)


@pytest.mark.parametrize(
    ("project", "requires"), [pytest.param(p, r, id=i) for i, p, r in UNHIDDEN]
)
def test_a_build_only_extra_whose_metadata_adds_nothing_unrecorded_passes(
    tmp_path: Path, project: Project, requires: Sequence[str]
) -> None:
    result = installed_verdict(tmp_path, project, requires, hidden_licenses())

    assert result.status is GateStatus.PASS, (result.status, rules(result))
    assert result.findings == ()
