"""P1-fix S8-R3: a nested extra named only in installed METADATA cannot hide a package.

The project asks for `parentpkg[assets]`. The installed METADATA of parentpkg says
`Requires-Dist: assetpkg[x]; extra == 'assets'`, and assetpkg says
`Requires-Dist: ncpkg; extra == 'x'`. When the lock edge from parentpkg to assetpkg does
not record the nested extra `x` (a hand-edited lock) and the extra brings a package with
a non-commercial license that the lock does not list, the gate must not pass: the finding
is license.unresolved or license.non_commercial. When the edge records the extra, the
package is checked as before. Run in process; the lock text is built here, the helpers are
in s08_support.py and s01_support.py.
"""

from __future__ import annotations

from pathlib import Path

from s01_support import make_license_factory, pyproject_text, write_dist
from s08_support import (
    LOCK_HEAD,
    REGISTRY_SOURCE,
    non_commercial_license,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import GateStatus

PARENT = "zznestparent"
ASSET = "zznestasset"
NC = "zznestnc"
FAILING = {"license.unresolved", "license.non_commercial"}


def record(name: str, body: str = "") -> str:
    return f'\n[[package]]\nname = "{name}"\nversion = "1.0"\n{REGISTRY_SOURCE}\n{body}'


def lock_text(*, edge_extra: bool, nc_listed: bool) -> str:
    asset_edge = (
        f'{{ name = "{ASSET}", extra = ["x"] }}'
        if edge_extra
        else (f'{{ name = "{ASSET}" }}')
    )
    text = (
        LOCK_HEAD
        + '[[package]]\nname = "fixture"\nversion = "0.0.1"\n'
        + 'source = { virtual = "." }\n'
        + f'dependencies = [\n    {{ name = "{PARENT}", extra = ["assets"] }},\n]\n\n'
        + "[package.metadata]\n"
        + f'requires-dist = [{{ name = "{PARENT}", extras = ["assets"], '
        + 'specifier = "==1.0" }]\n'
        + record(
            PARENT,
            f"\n[package.optional-dependencies]\nassets = [\n    {asset_edge},\n]\n",
        )
    )
    asset_body = ""
    if edge_extra or nc_listed:
        asset_body = (
            f'\n[package.optional-dependencies]\nx = [\n    {{ name = "{NC}" }},\n]\n'
        )
    text += record(ASSET, asset_body)
    if nc_listed:
        text += record(NC)
    return text


def verdict(
    workdir: Path,
    *,
    edge_extra: bool,
    nc_listed: bool,
    nc_license: str,
    nested_requirement: bool = True,
) -> tuple[GateStatus, set[str]]:
    tree, site = workdir / "tree", workdir / "site"
    tree.mkdir(parents=True)
    site.mkdir()
    write_dist(site, PARENT, "1.0")
    write_dist(site, ASSET, "1.0")
    write_dist(site, NC, "1.0", nc_license)
    parent_meta = site / f"{PARENT}-1.0.dist-info" / "METADATA"
    asset_meta = site / f"{ASSET}-1.0.dist-info" / "METADATA"
    with parent_meta.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"Requires-Dist: {ASSET}[x]; extra == 'assets'\n")
    with asset_meta.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("Provides-Extra: x\n")  # a real dist declares the extra it has
        if nested_requirement:
            handle.write(f"Requires-Dist: {NC}; extra == 'x'\n")
    (tree / "pyproject.toml").write_text(
        pyproject_text([f"{PARENT}[assets]==1.0"]), encoding="utf-8"
    )
    (tree / "uv.lock").write_text(
        lock_text(edge_extra=edge_extra, nc_listed=nc_listed), encoding="utf-8"
    )
    factory = make_license_factory(workdir / "factory")
    result = run_licenses(tree, factory, extra_metadata=str(site))
    return result.status, {item.rule for item in result.findings}


def test_a_nested_extra_missing_from_the_edge_cannot_hide_a_non_commercial_package(
    tmp_path: Path,
) -> None:
    status, rules = verdict(
        tmp_path,
        edge_extra=False,
        nc_listed=False,
        nc_license=non_commercial_license(),
    )

    assert status is not GateStatus.PASS, rules
    assert rules & FAILING, rules


def test_the_hidden_package_is_not_found_by_its_name(tmp_path: Path) -> None:
    status, rules = verdict(
        tmp_path,
        edge_extra=False,
        nc_listed=False,
        nc_license=non_commercial_license(),
    )

    assert status is GateStatus.FAIL
    assert rules <= FAILING | {"license.not_installed"}, rules


def test_with_the_extra_on_the_edge_a_clean_package_passes(tmp_path: Path) -> None:
    status, rules = verdict(tmp_path, edge_extra=True, nc_listed=True, nc_license="MIT")

    assert status is GateStatus.PASS, rules
    assert rules == set()


def test_with_the_extra_on_the_edge_a_non_commercial_package_is_found(
    tmp_path: Path,
) -> None:
    status, rules = verdict(
        tmp_path,
        edge_extra=True,
        nc_listed=True,
        nc_license=non_commercial_license(),
    )

    assert status is GateStatus.FAIL
    assert "license.non_commercial" in rules, rules


def test_without_a_nested_requirement_the_edge_needs_no_extra(tmp_path: Path) -> None:
    # Control: nothing in the installed assetpkg asks for the extra.
    status, rules = verdict(
        tmp_path,
        edge_extra=False,
        nc_listed=False,
        nc_license="MIT",
        nested_requirement=False,
    )

    assert status is GateStatus.PASS, rules
