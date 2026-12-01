"""S0-8 criterion F (Y3 of S0-1b): a reviewed license override is bound to what was reviewed.

An override in config/licenses.yaml applies only when it names the registry and the
sha256 digests of the artifacts reviewed, and the package record in uv.lock has that
registry and only those digests. Another registry, another or an additional digest, no
digests, a git or url source, a wheel added later, a different letter case and duplicate
entries are license.override_mismatch or license.unresolved, never a pass. An override
never excuses a non-commercial license. The real config/licenses.yaml carries the fields
for each entry (colorama 0.4.6 from PyPI, with the digests uv.lock records) and passes on
the real lock.

Assumptions (s08_support.py G6): an override has `registry` and `sha256` (a list of
lowercase hex digests) next to name, version and spdx. The scenario of the matrix is a
package that is locked for another platform and not installed (the override decides), or
installed with metadata that says nothing (the override decides too).
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from repo_support import REPO_ROOT
from s01_support import other_platform
from s08_support import (
    LOCK_HEAD,
    OTHER_REGISTRY,
    REGISTRY,
    REGISTRY_SOURCE,
    digest,
    edge_text,
    licenses_factory,
    licenses_verdict,
    non_commercial_license,
    package_record,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import GateResult, GateStatus

PKG = "reviewedpkg"
D1, D2, D3 = digest("artifact one"), digest("artifact two"), digest("artifact three")
PAIR = {"license.override_mismatch", "license.unresolved"}
GIT_SOURCE = 'source = { git = "https://example.invalid/repo.git?rev=abc#abc" }'
URL_SOURCE = 'source = { url = "https://example.invalid/reviewedpkg-1.0.tar.gz" }'
Entry = dict[str, Any]


def entry(**changes: object) -> Entry:
    """The reviewed entry for PKG 1.0; a value of None removes the field."""
    base: Entry = {
        "name": PKG,
        "version": "1.0",
        "spdx": "MIT",
        "registry": REGISTRY,
        "sha256": [D1, D2],
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not None}


@dataclass(frozen=True)
class Scenario:
    overrides: Sequence[Entry] = field(default_factory=lambda: [entry()])
    hashes: Sequence[str] = (D1, D2)
    source: str = REGISTRY_SOURCE
    installed: str | None = None  # None: not installed, locked for another platform


def files(scenario: Scenario) -> dict[str, str]:
    marker = (
        f"sys_platform == '{other_platform()}'" if scenario.installed is None else None
    )
    requirement = f"{PKG}==1.0" + (f"; {marker}" if marker else "")
    tail = f', marker = "{marker}"' if marker else ""
    lock = (
        LOCK_HEAD
        + '[[package]]\nname = "fixture"\nversion = "0.0.1"\nsource = { virtual = "." }\n'
        + f"dependencies = [\n    {edge_text(PKG, marker=marker)},\n]\n\n"
        + "[package.metadata]\n"
        + f'requires-dist = [{{ name = "{PKG}", specifier = "==1.0"{tail} }}]\n\n'
        + package_record(PKG, source=scenario.source, hashes=scenario.hashes)
    )
    pyproject = (
        '[project]\nname = "fixture"\nversion = "0.0.1"\n'
        f"dependencies = [{json.dumps(requirement)}]\n"
    )
    return {"pyproject.toml": pyproject, "uv.lock": lock}


def verdict(tmp_path: Path, scenario: Scenario) -> GateResult:
    factory = licenses_factory(
        tmp_path / "factory", json.dumps(list(scenario.overrides))
    )
    dists = {} if scenario.installed is None else {PKG: scenario.installed}
    return licenses_verdict(tmp_path, files(scenario), dists, factory=factory)


def rules(result: GateResult) -> set[str]:
    return {found.rule for found in result.findings}


def assert_never_a_pass(result: GateResult, *, pair: bool = True) -> None:
    assert result.status is not GateStatus.PASS, result
    assert not result.is_green
    if pair and result.status is GateStatus.FAIL:
        assert rules(result) & PAIR, rules(result)


# --- the matrix, for a package that is not installed ----------------------------------------

PASSING: tuple[tuple[str, Scenario], ...] = (
    ("exact", Scenario()),
    ("digest-order-is-free", Scenario(overrides=[entry(sha256=[D2, D1])])),
    (
        "sdist-only",
        Scenario(overrides=[entry(sha256=[D1])], hashes=(D1,)),
    ),
)
MISMATCH: tuple[tuple[str, Scenario], ...] = (
    (
        "other-registry-in-the-lock",
        Scenario(source=f'source = {{ registry = "{OTHER_REGISTRY}" }}'),
    ),
    (
        "other-registry-in-the-override",
        Scenario(overrides=[entry(registry=OTHER_REGISTRY)]),
    ),
    (
        "registry-in-another-letter-case",
        Scenario(overrides=[entry(registry=REGISTRY.replace("pypi", "PyPI"))]),
    ),
    ("digest-differs", Scenario(hashes=(D1, D3))),
    ("digest-added-to-the-lock", Scenario(hashes=(D1, D2, D3))),
    ("wheel-added-later", Scenario(overrides=[entry(sha256=[D1])], hashes=(D1, D2))),
    ("sdist-not-reviewed", Scenario(overrides=[entry(sha256=[D2])])),
    ("override-has-no-digests", Scenario(overrides=[entry(sha256=None)])),
    ("override-has-an-empty-digest-list", Scenario(overrides=[entry(sha256=[])])),
    ("override-has-no-registry", Scenario(overrides=[entry(registry=None)])),
    (
        "override-is-the-old-pin-only-form",
        Scenario(overrides=[entry(registry=None, sha256=None)]),
    ),
    (
        "reviewed-set-is-larger-than-the-lock",
        Scenario(overrides=[entry(sha256=[D1, D2, D3])]),
    ),
    (
        "reviewed-set-is-larger-than-a-one-digest-lock",
        Scenario(hashes=(D1,)),
    ),
    ("lock-record-has-no-digests", Scenario(hashes=())),
    (
        "digests-of-the-override-in-capitals",
        Scenario(overrides=[entry(sha256=[D1.upper(), D2.upper()])]),
    ),
    ("digests-of-the-lock-in-capitals", Scenario(hashes=(D1.upper(), D2.upper()))),
    ("git-source", Scenario(source=GIT_SOURCE, hashes=())),
    ("url-source", Scenario(source=URL_SOURCE, hashes=())),
)


@pytest.mark.parametrize("scenario", [pytest.param(s, id=i) for i, s in PASSING])
def test_an_override_that_names_the_reviewed_registry_and_digests_applies(
    tmp_path: Path, scenario: Scenario
) -> None:
    result = verdict(tmp_path, scenario)

    assert result.status is GateStatus.PASS, (result.status, rules(result))
    assert result.findings == ()


@pytest.mark.parametrize("scenario", [pytest.param(s, id=i) for i, s in MISMATCH])
def test_an_override_does_not_apply_to_anything_but_what_was_reviewed(
    tmp_path: Path, scenario: Scenario
) -> None:
    assert_never_a_pass(verdict(tmp_path, scenario))


def test_a_duplicate_entry_is_never_a_pass(tmp_path: Path) -> None:
    assert_never_a_pass(
        verdict(tmp_path, Scenario(overrides=[entry(), entry()])), pair=False
    )


def test_a_duplicate_entry_with_other_digests_is_never_a_pass(tmp_path: Path) -> None:
    other = entry(sha256=[D1, D2, D3])
    assert_never_a_pass(
        verdict(tmp_path, Scenario(overrides=[entry(), other])), pair=False
    )


def test_an_entry_for_another_version_does_not_cover_this_one(tmp_path: Path) -> None:
    other = entry(version="1.1")
    result = verdict(tmp_path, Scenario(overrides=[other]))

    assert result.status is not GateStatus.PASS, result


# --- the same for a package that is installed with metadata that says nothing -----------------

INSTALLED_PASSING: tuple[tuple[str, Scenario], ...] = (
    ("exact", Scenario(installed="UNKNOWN")),
)
INSTALLED_MISMATCH: tuple[tuple[str, Scenario], ...] = (
    ("digest-differs", Scenario(installed="UNKNOWN", hashes=(D1, D3))),
    ("digest-added-to-the-lock", Scenario(installed="UNKNOWN", hashes=(D1, D2, D3))),
    (
        "other-registry-in-the-lock",
        Scenario(
            installed="UNKNOWN", source=f'source = {{ registry = "{OTHER_REGISTRY}" }}'
        ),
    ),
    (
        "override-has-no-digests",
        Scenario(installed="UNKNOWN", overrides=[entry(sha256=None)]),
    ),
    (
        "override-has-no-registry",
        Scenario(installed="UNKNOWN", overrides=[entry(registry=None)]),
    ),
    (
        "reviewed-set-is-larger-than-the-lock",
        Scenario(installed="UNKNOWN", overrides=[entry(sha256=[D1, D2, D3])]),
    ),
    (
        "reviewed-set-is-smaller-than-the-lock",
        Scenario(installed="UNKNOWN", overrides=[entry(sha256=[D1])]),
    ),
    ("git-source", Scenario(installed="UNKNOWN", source=GIT_SOURCE, hashes=())),
)


@pytest.mark.parametrize(
    "scenario", [pytest.param(s, id=i) for i, s in INSTALLED_PASSING]
)
def test_a_reviewed_override_decides_for_an_installed_package_with_no_license(
    tmp_path: Path, scenario: Scenario
) -> None:
    result = verdict(tmp_path, scenario)

    assert result.status is GateStatus.PASS, (result.status, rules(result))


@pytest.mark.parametrize(
    "scenario", [pytest.param(s, id=i) for i, s in INSTALLED_MISMATCH]
)
def test_a_mismatched_override_does_not_decide_for_an_installed_package(
    tmp_path: Path, scenario: Scenario
) -> None:
    assert_never_a_pass(verdict(tmp_path, scenario))


def test_an_exact_override_never_excuses_a_non_commercial_license(
    tmp_path: Path,
) -> None:
    result = verdict(tmp_path, Scenario(installed=non_commercial_license()))

    assert result.status is GateStatus.FAIL, result
    assert "license.non_commercial" in rules(result), rules(result)


# --- the real config/licenses.yaml -----------------------------------------------------------

REAL_CONFIG = REPO_ROOT / "config" / "licenses.yaml"
HEX64 = re.compile(r"[0-9a-f]{64}")
FIELDS = {"name", "version", "spdx", "registry", "sha256"}


def real_overrides() -> list[Entry]:
    data = cast(
        "dict[str, Any]", yaml.safe_load(REAL_CONFIG.read_text(encoding="utf-8"))
    )
    return cast("list[Entry]", data["overrides"])


def locked(name: str, version: str) -> Mapping[str, Any]:
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    records = [
        item
        for item in cast("list[Mapping[str, Any]]", lock["package"])
        if item["name"] == name and item["version"] == version
    ]
    assert len(records) == 1, f"uv.lock has {len(records)} records of {name} {version}"
    return records[0]


def recorded_digests(record: Mapping[str, Any]) -> set[str]:
    hashes: list[str] = []
    if "sdist" in record:
        hashes.append(record["sdist"]["hash"])
    hashes += [item["hash"] for item in record.get("wheels", [])]
    assert hashes, "the record has no digests"
    return {item.removeprefix("sha256:") for item in hashes}


def test_every_real_override_has_the_fields_for_its_registry_and_digests() -> None:
    entries = real_overrides()
    assert entries, "the factory has no reviewed override"
    for item in entries:
        assert set(item) == FIELDS, (item.get("name"), sorted(item))
        assert str(item["registry"]).startswith("https://")
        digests = cast("list[object]", item["sha256"])
        assert isinstance(digests, list) and digests
        assert all(HEX64.fullmatch(str(one)) for one in digests)
        assert len(set(digests)) == len(digests)


def test_the_real_colorama_entry_names_pypi_and_the_digests_the_lock_records() -> None:
    entries = [item for item in real_overrides() if item["name"] == "colorama"]
    assert len(entries) == 1, "colorama must be reviewed exactly once"
    item = entries[0]
    record = locked("colorama", "0.4.6")

    assert item["version"] == "0.4.6"
    assert item["spdx"] == "BSD-3-Clause"
    assert item["registry"] == "https://pypi.org/simple"
    assert record["source"] == {"registry": item["registry"]}
    assert set(item["sha256"]) == recorded_digests(record)


def test_the_real_config_passes_on_the_real_lock() -> None:
    result = run_licenses(REPO_ROOT, REPO_ROOT)

    assert result.status is GateStatus.PASS, (result.status, rules(result))
    assert result.findings == ()
