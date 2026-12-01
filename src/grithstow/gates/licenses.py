"""License gate: names and versions from uv.lock, licenses from installed metadata.

Metadata comes from the stdlib `importlib.metadata`; no extra tool. Matching is
casefolded with spaces, `-`, `_` and `.` removed, so every spelling of a
non-commercial license hits. `OR` needs one allowed atom, `AND` needs all. A
license that is unknown, missing or not installed fails the gate. One exception: a
package that is certainly inactive on this platform and has a reviewed entry in
config/licenses.yaml with the same name, version and an allowed license. A finding gives
the lock file line and a reason, never a name, version or license text.
"""

from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import cast

from grithstow import __version__
from grithstow.gates.environment import is_inside
from grithstow.gates.lockfile import (
    LOCKFILE,
    UNRESOLVED_RULE,
    Lock,
    LockedPackage,
    Node,
    missing_edges,
    normalize_name,
    read_lock,
    stale_findings,
)
from grithstow.gates.models import Finding, GateError, GateResult, GateStatus
from grithstow.gates.scan import load_denylist, read_config

GATE_TOOL = "grithstow.licenses"
_STRIP = re.compile(r"[\s\-_.]+")
_SPLIT = re.compile(r"\s+(?:OR|AND)\s+|[()]", re.IGNORECASE)
_OPERATOR = re.compile(r"\s+(OR|AND)\s+", re.IGNORECASE)


def fold(text: str) -> str:
    return _STRIP.sub("", text.casefold())


@dataclass(frozen=True, slots=True)
class Override:
    name: str
    version: str
    spdx: str
    registry: object
    sha256: frozenset[str]


@dataclass(frozen=True, slots=True)
class LicensePolicy:
    allowed: frozenset[str]
    markers: tuple[str, ...]
    overrides: tuple[Override, ...]


def _digests(value: object, *, prefix: str = "") -> frozenset[str]:
    if not isinstance(value, list) or not value:
        return frozenset()
    items = cast("list[object]", value)
    digests: set[str] = set()
    for item in items:
        if not isinstance(item, str) or not item.startswith(prefix):
            return frozenset()
        digest = item.removeprefix(prefix)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            return frozenset()
        digests.add(digest)
    return frozenset(digests)


def _artifacts(table: dict[str, object]) -> frozenset[str]:
    wheels = table.get("wheels", [])
    if not isinstance(wheels, list):
        return frozenset()
    artifacts = list(cast("list[object]", wheels))
    if "sdist" in table:
        artifacts.append(table["sdist"])
    return _digests(
        [
            cast("dict[str, object]", item).get("hash")
            if isinstance(item, dict)
            else None
            for item in artifacts
        ],
        prefix="sha256:",
    )


def load_policy(factory_root: Path) -> LicensePolicy:
    raw = read_config(factory_root, "licenses.yaml")
    if not isinstance(raw, dict):
        raise GateError("config/licenses.yaml is not a mapping")
    data = cast("dict[str, object]", raw)
    allowed = data.get("allowed")
    if not isinstance(allowed, list) or not allowed:
        raise GateError("config/licenses.yaml has no allowed list")
    overrides: list[Override] = []
    raw_overrides = data.get("overrides")
    for item in (
        cast("list[object]", raw_overrides) if isinstance(raw_overrides, list) else []
    ):
        if not isinstance(item, dict):
            raise GateError("config/licenses.yaml: an override is not a mapping")
        entry = cast("dict[str, object]", item)
        name, version, spdx = entry.get("name"), entry.get("version"), entry.get("spdx")
        if not (
            isinstance(name, str) and isinstance(version, str) and isinstance(spdx, str)
        ):
            raise GateError(
                "config/licenses.yaml: an override needs name, version, spdx"
            )
        overrides.append(
            Override(
                name=normalize_name(name),
                version=version,
                spdx=spdx,
                registry=entry.get("registry"),
                sha256=_digests(entry.get("sha256")),
            )
        )
    markers = _non_commercial_markers(factory_root)
    return LicensePolicy(
        allowed=frozenset(fold(str(item)) for item in cast("list[object]", allowed)),
        markers=markers,
        overrides=tuple(overrides),
    )


def _non_commercial_markers(factory_root: Path) -> tuple[str, ...]:
    """Folded stems of the forbidden license patterns in config/denylist.yaml."""
    policy = load_denylist(factory_root)
    markers = {fold(pattern.replace("*", "")) for pattern in policy.licenses}
    markers.discard("")
    if not markers:
        raise GateError("config/denylist.yaml lists no forbidden licenses")
    return tuple(sorted(markers))


def _atoms(expression: str) -> list[str]:
    return [piece.strip() for piece in _SPLIT.split(expression) if piece.strip()]


def _evaluate(expression: str, policy: LicensePolicy) -> bool:
    """True when the SPDX-style expression is allowed (AND needs all, OR needs one)."""
    cleaned = expression.strip()
    if not cleaned:
        return False
    parenthesised = "(" in cleaned or ")" in cleaned
    operators = {match.upper() for match in _OPERATOR.findall(cleaned)}
    atoms = _atoms(cleaned)
    verdicts = [fold(atom) in policy.allowed for atom in atoms]
    if parenthesised and len(operators) > 1:
        return all(verdicts)  # mixed operators: the stricter reading
    if operators == {"OR"}:
        return any(verdicts)
    return bool(verdicts) and all(verdicts)


def license_texts(dist: metadata.Distribution) -> tuple[str | None, list[str]]:
    """(License-Expression, other license strings) from the installed metadata."""
    meta = dist.metadata
    expression = meta.get("License-Expression")
    others: list[str] = []
    field = meta.get("License")
    if field and field.strip().upper() != "UNKNOWN":
        others.append(field.strip())
    for classifier in meta.get_all("Classifier") or []:
        if classifier.startswith("License ::"):
            tail = classifier.split("::")[-1].strip()
            if tail and tail != "OSI Approved":
                others.append(tail)
    return (expression.strip() if expression else None), others


def metadata_path(code: Sequence[Path]) -> list[str]:
    """sys.path without folders that hold code under test.

    A dist-info folder committed next to the code must not answer for a package. The
    environment the interpreter runs from stays, wherever it is.
    """
    environment = Path(sys.prefix)
    kept: list[str] = []
    for item in sys.path:
        if not item or not os.path.isabs(item):
            continue
        entry = Path(item)
        own = any(is_inside(entry, folder) for folder in code)
        if not own or is_inside(entry, environment):
            kept.append(item)
    return kept


def extra_metadata_path(raw: str, code: Sequence[Path]) -> list[str]:
    """Folders of a caller's PYTHONPATH that may be read for package metadata.

    Data only, and only in a partial run (see runner.run_gates): nothing is imported
    from them, and the interpreter's own environment goes first.
    """
    return [
        item
        for item in raw.split(os.pathsep)
        if os.path.isabs(item)
        and not any(is_inside(Path(item), folder) for folder in code)
    ]


def find_installed(name: str, path: Sequence[str]) -> metadata.Distribution | None:
    for dist in metadata.distributions(name=name, path=list(path)):
        return dist
    return None


def _verdict(texts: Sequence[str], policy: LicensePolicy) -> bool:
    return bool(texts) and all(_evaluate(text, policy) for text in texts)


def _is_non_commercial(texts: Sequence[str], policy: LicensePolicy) -> bool:
    folded = [fold(text) for text in texts]
    return any(marker in item for item in folded for marker in policy.markers)


def check_package(
    package: LockedPackage, policy: LicensePolicy, path: Sequence[str], node: Node
) -> list[Finding]:
    def finding(rule: str, message: str) -> list[Finding]:
        return [
            Finding(
                rule=rule,
                path=LOCKFILE,
                line=package.line,
                message=f"the package recorded here: {message}",
            )
        ]

    overrides = [
        item
        for item in policy.overrides
        if item.name == normalize_name(package.name) and item.version == package.version
    ]
    reviewed: list[str] = []
    mismatch: list[Finding] = []
    if overrides:
        source = node.table.get("source")
        registry = (
            cast("dict[str, object]", source).get("registry")
            if isinstance(source, dict)
            else None
        )
        item = overrides[0]
        if (
            len(overrides) == 1
            and node.has_registry
            and item.registry == registry
            and item.sha256
            and item.sha256 == _artifacts(node.table)
        ):
            reviewed.append(item.spdx)
        else:
            mismatch = finding(
                "license.override_mismatch",
                "override does not match the registry and artifacts",
            )
    dist = find_installed(package.name, path)
    installed = dist is not None and package.version in ("", dist.version)
    if dist is None or not installed:
        if package.active:
            if dist is None:
                return mismatch + finding(
                    "license.not_installed", "not installed; license unknown"
                )
            return mismatch + finding(
                "license.version_mismatch",
                "the installed version differs from the lockfile",
            )
        if not reviewed:
            return mismatch + finding(
                "license.not_installed",
                "not installed and inactive on this platform; config/licenses.yaml "
                "has no reviewed entry for this version",
            )
        texts = reviewed
        allowed = _verdict(reviewed, policy)
    else:
        expression, others = license_texts(dist)
        texts = ([expression] if expression else []) + others
        allowed = _verdict([expression] if expression else others, policy)
        if not allowed:  # missing or wrong metadata: the reviewed entry decides
            allowed = _verdict(reviewed, policy)
        texts += reviewed
    if _is_non_commercial(texts, policy):
        return mismatch + finding("license.non_commercial", "non-commercial license")
    if not texts:
        return mismatch + finding(
            "license.unknown", "no license in the installed metadata"
        )
    if not allowed:
        return mismatch + finding(
            "license.not_allowed", "license not on the allow-list"
        )
    return mismatch


def _unrecorded(
    lock: Lock,
    package: LockedPackage,
    path: Sequence[str],
    build_extras: frozenset[str],
) -> list[Finding]:
    """license.unresolved: the installed package needs something the lock leaves out."""
    dist = find_installed(package.name, path)
    if dist is None or dist.version != package.version:
        return []

    def empty_extras(index: int, extras: frozenset[str]) -> bool:
        # uv can omit an extra that adds no dependencies.
        node = lock.nodes[index]
        target = find_installed(node.name, path)
        if target is None or target.version != node.version or target.requires:
            return False
        declared = target.metadata.get_all("Provides-Extra") or []
        return extras <= {normalize_name(extra) for extra in declared}

    missed = missing_edges(
        lock,
        package.index,
        dist.requires or [],
        build_extras,
        empty_extras=empty_extras,
    )
    if not missed:
        return []
    return [
        Finding(
            rule=UNRESOLVED_RULE,
            path=LOCKFILE,
            line=package.line,
            message=f"{missed} requirements of the installed package are not recorded",
        )
    ]


def run_licenses(
    tree: Path,
    factory_root: Path,
    *,
    checkout: Path | None = None,
    extra_metadata: str = "",
) -> GateResult:
    """Check the lock in `tree` (a copy of HEAD taken from `checkout`)."""
    started = time.monotonic()
    findings: list[Finding] = []
    status = GateStatus.PASS
    detail = ""
    try:
        policy = load_policy(factory_root)
        lock = read_lock(tree)
        code = [tree, factory_root, checkout or tree]
        path = metadata_path(code) + extra_metadata_path(extra_metadata, code)
        packages = lock.packages()

        def installed_version(name: str) -> str | None:
            dist = find_installed(name, path)
            return None if dist is None else dist.version

        build_extras: dict[int, frozenset[str]] = {}
        try:
            stale = stale_findings(tree, lock, installed_version, build_extras)
        finally:
            for package in packages:
                findings.extend(
                    check_package(package, policy, path, lock.nodes[package.index])
                )
                findings.extend(
                    _unrecorded(
                        lock,
                        package,
                        path,
                        build_extras.get(package.index, frozenset()),
                    )
                )
            findings.extend(lock.open_findings())
        findings.extend(stale)
        detail = f"{len(packages)} locked packages checked"
        if findings:
            status = GateStatus.FAIL
    except GateError as exc:
        status = GateStatus.ERROR
        detail = str(exc)
        findings.extend(exc.findings)
    return GateResult(
        gate="licenses",
        status=status,
        tool=GATE_TOOL,
        tool_version=__version__,
        seconds=time.monotonic() - started,
        findings=tuple(findings),
        detail=detail,
    )
