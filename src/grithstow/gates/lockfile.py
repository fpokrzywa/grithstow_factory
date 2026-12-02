"""uv.lock: what is locked, what is active on this platform, and whether it is fresh.

Everything here is offline. A package counts as inactive only when every way to reach it
from the project passes a marker that is certainly false here; anything uncertain counts
as active. Freshness (rule license.lock_stale) compares the dependencies pyproject.toml
declares with the ones the lock recorded for the project, and requires a dependency edge
for each, so that nothing is declared that the license check never sees. An edge must
end at a package record (rule license.unresolved).

Messages give a file, a table and a number, never a name, version, URL or marker: those
are file content, and a requirement can hold a credential.
"""

from __future__ import annotations

import ipaddress
import re
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from packaging.requirements import Requirement as ParsedRequirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from grithstow.gates.markers import evaluate_marker, marker_environment
from grithstow.gates.models import Finding, GateError

LOCKFILE = "uv.lock"
MANIFEST = "pyproject.toml"
STALE_RULE = "license.lock_stale"
UNRESOLVED_RULE = "license.unresolved"
LOCK_VERSION = 1
# A requirement's name and extras: what comes before its version specifier.
_NAME_AND_EXTRAS = re.compile(r"[ \t]*[A-Za-z0-9._-]+[ \t]*(?:\[[^\]]*\])?")
# What a version specifier is written with: printable ASCII, space and tab.
_SPECIFIER_TEXT = re.compile(r"[\t\x20-\x7e]*")
# The characters of a registry URL (no space, control, userinfo, query, fragment or
# backslash), its path (a % starts an escape), its port, and one label of a host name.
_URL_TEXT = re.compile(r"https://[A-Za-z0-9._~!$&'()*+,;=:%/\[\]-]+")
_URL_PATH = re.compile(r"(?:/(?:[A-Za-z0-9._~!$&'()*+,;=:/-]|%[0-9A-Fa-f]{2})*)?")
_PORT = re.compile(r"(?::[0-9]+)?")
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
# What uv records for a direct source besides name, extras, specifier and marker.
_SOURCE_KEYS = ("git", "url", "path", "directory", "editable", "virtual", "index")
_KNOWN_KEYS = frozenset({"name", "extras", "specifier", "marker", *_SOURCE_KEYS})
# A package from anywhere but an index: nothing offline says what it is.
_DIRECT_SOURCES = frozenset(_SOURCE_KEYS) - {"index"}
# Tables of other tools that declare dependencies uv never locks.
_FOREIGN_TABLES = (
    ("tool", "poetry", "dependencies"),
    ("tool", "poetry", "dev-dependencies"),
    ("tool", "poetry", "group"),
    ("tool", "pdm", "dev-dependencies"),
    ("tool", "uv", "workspace"),
    ("tool", "uv", "override-dependencies"),
    ("tool", "uv", "exclude-dependencies"),
    ("tool", "uv", "dependency-metadata"),
)
# Tables of packages that are only installed to build something; uv records no edge.
_BUILD_TABLES = (
    ("build-system", "requires"),
    ("tool", "uv", "build-constraint-dependencies"),
)


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).casefold()


def _mapping(value: object, where: str) -> dict[str, object]:
    """A table; an absent one is empty and anything else is an error."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise GateError(f"{where} is not a table")
    return cast("dict[str, object]", value)


def _items(value: object, where: str) -> list[object]:
    """A list; an absent one is empty and anything else is an error."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise GateError(f"{where} is not a list")
    return cast("list[object]", value)


def _strings(value: object, where: str) -> list[str]:
    found: list[str] = []
    for item in _items(value, where):
        if not isinstance(item, str):
            raise GateError(f"{where} is not a list of strings")
        found.append(item)
    return found


def _dig(data: Mapping[str, object], names: tuple[str, ...]) -> object:
    current: object = data
    for depth, name in enumerate(names):
        where = f"{MANIFEST}: {'.'.join(names[:depth]) or 'the file'}"
        current = _mapping(current, where).get(name)
    return current


@dataclass(frozen=True, slots=True)
class Edge:
    name: str
    version: str | None
    marker: str | None
    extras: frozenset[str]
    table: str  # "", "extra:<name>" or "group:<name>", for the project's own edges


@dataclass(frozen=True, slots=True)
class LockedPackage:
    name: str
    version: str
    line: int
    index: int  # of its record in the lock
    active: bool = True


@dataclass(frozen=True, slots=True)
class Node:
    name: str
    version: str
    line: int
    is_root: bool
    is_direct: bool  # from git, a URL or a folder instead of an index
    has_registry: bool  # the source is a registry with a non-empty URL string
    edges: tuple[Edge, ...]
    environments: tuple[str, ...]  # resolution-markers: where this version is used
    table: dict[str, object]


@dataclass(frozen=True, slots=True)
class Lock:
    nodes: tuple[Node, ...]
    root: Node | None

    def packages(self) -> list[LockedPackage]:
        """Every locked dependency (not the project), marked active or inactive.

        A record that nothing in the project reaches is in the list too.
        """
        active = self.reach(every_edge=False)
        known = self.reach(every_edge=True)
        found: list[LockedPackage] = []
        for index, node in enumerate(self.nodes):
            if node.is_root:
                continue
            inactive = self.root is not None and index in known and index not in active
            found.append(
                LockedPackage(
                    node.name, node.version, node.line, index, active=not inactive
                )
            )
        return found

    def targets(self, edge: Edge) -> Iterator[int]:
        wanted = normalize_name(edge.name)
        for index, node in enumerate(self.nodes):
            if normalize_name(node.name) == wanted and (
                edge.version is None or node.version == edge.version
            ):
                yield index

    def reach(self, *, every_edge: bool) -> set[int]:
        """Nodes reachable from the project.

        Without `every_edge`, an edge or a node whose marker is certainly false on this
        platform is not followed.
        """
        if self.root is None:
            return set()
        start = self.nodes.index(self.root)
        seen = {start}
        queue = [start]
        while queue:
            for edge in self.nodes[queue.pop()].edges:
                if not every_edge and _is_false(edge.marker):
                    continue
                for index in self.targets(edge):
                    if index in seen or (not every_edge and self._is_ruled_out(index)):
                        continue
                    seen.add(index)
                    queue.append(index)
        return seen

    def _is_ruled_out(self, index: int) -> bool:
        environments = self.nodes[index].environments
        return bool(environments) and all(_is_false(item) for item in environments)

    def build_extras_met(
        self,
        index: int,
        extras: frozenset[str],
        active: set[int],
        installed: Callable[[str], str | None],
    ) -> bool:
        if extras and self._is_ruled_out(index):
            return False
        pending = [(index, extra) for extra in sorted(extras)]
        seen: set[tuple[int, str]] = set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            parent, extra = key
            edges = [
                edge
                for edge in self.nodes[parent].edges
                if edge.table == f"extra:{extra}"
            ]
            if not edges:
                return False
            for edge in edges:
                if _is_false(edge.marker):
                    return False
                targets = [
                    target
                    for target in self.targets(edge)
                    if target in active
                    and not self._is_ruled_out(target)
                    and self.nodes[target].version
                    and self.nodes[target].version
                    == installed(normalize_name(edge.name))
                ]
                if not targets:
                    return False
                pending.extend(
                    (target, child) for target in targets for child in edge.extras
                )
        return True

    def requested_extras(
        self, index: int, build_extras: frozenset[str] = frozenset()
    ) -> frozenset[str]:
        """The extras build requirements or lock edges ask for of one record."""
        return build_extras.union(
            extra
            for node in self.nodes
            for edge in node.edges
            if edge.extras and index in self.targets(edge)
            for extra in edge.extras
        )

    def open_findings(self) -> list[Finding]:
        """license.unresolved: the graph is not closed, or a record says too little."""
        found: dict[Finding, None] = {}

        def unresolved(node: Node, message: str) -> None:
            item = Finding(
                rule=UNRESOLVED_RULE, path=LOCKFILE, line=node.line, message=message
            )
            found[item] = None

        for node in self.nodes:
            for number, edge in enumerate(node.edges, start=1):
                ends = [self.nodes[index] for index in self.targets(edge)]
                if not ends:
                    message = f"dependency {number} of this package has no record"
                    unresolved(node, message)
                # uv records an extra on an edge only if it adds dependencies.
                for extra in sorted(edge.extras):
                    if not all(
                        any(item.table == f"extra:{extra}" for item in end.edges)
                        for end in ends
                    ):
                        message = f"an extra of dependency {number} has no record"
                        unresolved(node, message)
            if not node.is_root and not _is_version(node.version):
                unresolved(node, "this package record has no valid version")
            if not node.is_root and node.is_direct:
                unresolved(node, "this package does not come from a package index")
            elif not node.is_root and not node.has_registry:
                unresolved(node, "this package record has no valid registry source")
        return list(found)


def _is_false(marker: str | None) -> bool:
    return marker is not None and evaluate_marker(marker) is False


def _read_toml(path: Path) -> tuple[str, dict[str, object]] | None:
    try:
        text = path.read_bytes().decode("utf-8")
        return text, cast("dict[str, object]", tomllib.loads(text))
    except FileNotFoundError:
        return None
    except tomllib.TOMLDecodeError as exc:
        # The parser's message quotes what it read; only its line number is safe.
        line = re.search(r"\(at line (\d+), column \d+\)$", str(exc))
        where = f" (line {line[1]})" if line else ""
        raise GateError(f"{path.name} is not valid TOML{where}") from None
    except (ValueError, RecursionError):
        raise GateError(f"{path.name} is not valid TOML") from None
    except OSError as exc:
        raise GateError(f"{path.name} is unreadable ({type(exc).__name__})") from exc


def _edges(table: dict[str, object]) -> tuple[Edge, ...]:
    where = f"{LOCKFILE}: the dependencies of a package"
    raw = [("", item) for item in _items(table.get("dependencies"), where)]
    for key, kind in (
        ("optional-dependencies", "extra"),
        ("dev-dependencies", "group"),
    ):
        for name, items in _mapping(table.get(key), where).items():
            label = f"{kind}:{normalize_name(name)}"
            raw.extend((label, item) for item in _items(items, where))
    edges: list[Edge] = []
    for label, item in raw:
        entry = _mapping(item, where)
        name, version, marker = (
            entry.get("name"),
            entry.get("version"),
            entry.get("marker"),
        )
        if not isinstance(name, str):
            raise GateError(f"{LOCKFILE}: a dependency entry has no name")
        if not isinstance(version, str | None) or not isinstance(marker, str | None):
            raise GateError(f"{LOCKFILE}: a dependency entry is unreadable")
        extras = _strings(entry.get("extra"), where)
        edges.append(
            Edge(
                name=name,
                version=version,
                marker=marker,
                extras=frozenset(normalize_name(extra) for extra in extras),
                table=label,
            )
        )
    return tuple(edges)


def read_lock(tree: Path) -> Lock:
    loaded = _read_toml(tree / LOCKFILE)
    if loaded is None:
        raise GateError(f"{LOCKFILE} is missing")
    text, data = loaded
    if data.get("version") != LOCK_VERSION or isinstance(data.get("version"), bool):
        raise GateError(f"{LOCKFILE} has an unknown version")
    # The line of each [[package]] header, in order.
    headers = [
        number
        for number, line in enumerate(text.split("\n"), start=1)
        if re.fullmatch(r"\s*\[\[\s*package\s*\]\]\s*(?:#.*)?", line)
    ]
    items = _items(data.get("package"), f"{LOCKFILE}: package")
    if len(headers) != len(items):
        raise GateError(f"{LOCKFILE} does not list its packages as [[package]] tables")
    nodes: list[Node] = []
    for line, item in zip(headers, items, strict=True):
        table = _mapping(item, f"{LOCKFILE}: a package entry")
        name, version = table.get("name"), table.get("version")
        if not isinstance(name, str) or not isinstance(version, str | None):
            raise GateError(f"{LOCKFILE}: a package entry has no name or version")
        # A source that is not a table is no source (a finding), not a read error.
        raw_source = table.get("source")
        source = (
            cast("dict[str, object]", raw_source)
            if isinstance(raw_source, dict)
            else {}
        )
        registry = source.get("registry")
        is_root = source.get("virtual") == "." or source.get("editable") == "."
        environments = table.get("resolution-markers")
        nodes.append(
            Node(
                name=name,
                version=version or "",
                line=line,
                is_root=is_root,
                is_direct=bool(_DIRECT_SOURCES & source.keys()),
                has_registry=set(source) == {"registry"} and is_registry(registry),
                edges=_edges(table),
                environments=tuple(
                    _strings(environments, f"{LOCKFILE}: resolution-markers")
                ),
                table=table,
            )
        )
    roots = [node for node in nodes if node.is_root]
    if len(roots) > 1:
        raise GateError(f"{LOCKFILE} names {len(roots)} projects, not one")
    return Lock(nodes=tuple(nodes), root=roots[0] if roots else None)


def missing_edges(
    lock: Lock,
    index: int,
    requires: Sequence[str],
    build_extras: frozenset[str] = frozenset(),
    *,
    empty_extras: Callable[[int, frozenset[str]], bool] | None = None,
) -> int:
    """How many requirements of an installed package its record has no edge for.

    A requirement needs one unless its marker is certainly false here, for the package
    itself and for every extra that is asked for. `requires` is the package's own
    Requires-Dist, whose folded lines are unfolded.
    """
    edges: dict[str, list[Edge]] = {}
    for edge in lock.nodes[index].edges:
        edges.setdefault(normalize_name(edge.name), []).append(edge)
    extras = ("", *lock.requested_extras(index, build_extras))
    missed = 0
    for folded in requires:
        text = re.sub(r"\n[ \t]*", " ", folded)
        rest = text
        requested: frozenset[str] = frozenset()
        try:
            parsed = ParsedRequirement(text)
            name = None if parsed.url else normalize_name(parsed.name)
            requested = frozenset(normalize_name(extra) for extra in parsed.extras)
            if parsed.url:  # it may hold a ';', its marker comes after it
                rest = text.partition("@")[2].lstrip(" \t")[len(parsed.url) :]
        except (ValueError, RecursionError):
            name = None  # unreadable: no edge can be known to cover it
        # What packaging parsed as the marker, as written: str() of the parsed one has
        # lost the escapes in its literals, which are not certain (see markers.py).
        _, _, marker = rest.partition(";")
        needed = any(
            evaluate_marker(marker, {**marker_environment(), "extra": extra})
            is not False
            for extra in extras
        )
        if needed and (
            name is None
            or not any(
                not requested
                or (
                    not _is_false(edge.marker)
                    and (
                        requested <= edge.extras
                        or (
                            empty_extras is not None
                            and (targets := tuple(lock.targets(edge)))
                            and all(
                                empty_extras(target, requested - edge.extras)
                                for target in targets
                            )
                        )
                    )
                )
                for edge in edges.get(name, ())
            )
        ):
            missed += 1
    return missed


# freshness -------------------------------------------------------------------------


def _marker_text(text: str) -> str:
    """One spelling per marker: quotes, spaces, and uv's full-version form."""
    single = re.sub(r"\s+", " ", text.replace('"', "'")).strip()
    single = re.sub(r"\s*(===|==|!=|<=|>=|~=|<|>)\s*", r" \1 ", single)
    return re.sub(r"\bpython_version\b", "python_full_version", single)


def is_registry(value: object) -> bool:
    """True for a plain https URL: a host, an optional port and a path, nothing else."""
    if not isinstance(value, str) or not _URL_TEXT.fullmatch(value):
        return False
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
        if ":" in host:
            ipaddress.IPv6Address(host)
            written = f"[{host}]"
        elif host.rpartition(".")[2].isdigit():  # only an address ends in a number
            written = str(ipaddress.IPv4Address(host))
        else:
            written = host
            if len(host) > 253 or not all(map(_HOST_LABEL.fullmatch, host.split("."))):
                return False
    except ValueError:
        return False
    # The authority is that host and a port and nothing more: no userinfo, empty port or
    # text after a bracket. An address has no zone id (the one % it may have).
    return (
        port != 0
        and "%" not in host
        and _PORT.fullmatch(parts.netloc.lower().removeprefix(written)) is not None
        and _URL_PATH.fullmatch(parts.path) is not None
    )


class _MalformedError(GateError):
    """A requirement or a version specifier that PEP 508 or PEP 440 does not allow."""


def _specifier(text: str) -> SpecifierSet:
    """A version specifier as written; _MalformedError for anything malformed.

    Nothing is repaired: packaging drops an empty clause, strips every kind of space and
    lets `===` compare with any text, so those are checked here.
    """
    clauses = text.split(",") if text.strip() else []
    try:
        if not _SPECIFIER_TEXT.fullmatch(text) or not all(map(str.strip, clauses)):
            raise ValueError
        found = SpecifierSet(text)
        for item in found:
            wildcard = ".*" if item.operator in ("==", "!=") else ""
            Version(item.version.removesuffix(wildcard))
    except ValueError:
        raise _MalformedError(
            f"{MANIFEST} or {LOCKFILE}: a version specifier is malformed"
        ) from None
    return found


def _is_version(text: str) -> bool:
    try:
        Version(text)
    except ValueError:
        return False
    return True


def _allows(specifier: SpecifierSet, version: str) -> bool:
    """Whether a locked version meets every clause; one that is no version does not.

    A pre-release counts like any other version: it is the one that was resolved.
    """
    return _is_version(version) and specifier.contains(version, prereleases=True)


@dataclass(frozen=True, slots=True)
class Requirement:
    name: str
    extras: str
    specifier: SpecifierSet
    marker: str
    source: str = ""


@dataclass(frozen=True, slots=True)
class Declared:
    """One requirement of pyproject.toml."""

    requirement: Requirement
    table: str  # the project's edges it must be among (see Edge.table)
    marker: str | None  # as written, without the clause uv adds for an extra
    where: str  # for messages


def _extras(items: Iterable[str]) -> str:
    return ",".join(sorted(normalize_name(item) for item in items if item.strip()))


def _parse(text: str, where: str) -> ParsedRequirement:
    """One requirement of pyproject.toml; _MalformedError when PEP 508 has no such form."""
    try:
        parsed = ParsedRequirement(text)
        canonicalize_name(parsed.name, validate=True)
    except (ValueError, RecursionError):
        message = f"{MANIFEST}: {where} is not a valid requirement"
        raise _MalformedError(message) from None
    if parsed.url is not None:
        raise GateError(
            f"{MANIFEST}: {where} cannot be compared with {LOCKFILE} offline "
            "(a direct reference)"
        )
    # The clauses as written: packaging has already dropped the empty ones.
    clauses = _NAME_AND_EXTRAS.sub("", text.partition(";")[0], count=1).strip(" \t")
    if clauses.startswith("("):
        clauses = clauses[1:].removesuffix(")").strip(" \t") or ","  # () is empty
    _specifier(clauses)
    return parsed


def _declared(
    text: str, table: str, sources: dict[str, object], where: str
) -> Declared:
    parsed = _parse(text, where)
    name = normalize_name(parsed.name)
    written = text.partition(";")[2].strip()
    marker = _marker_text(written)
    if table.startswith("extra:"):
        inner = f"({marker})" if re.search(r"\bor\b", marker) else marker
        clause = f"extra == '{table.removeprefix('extra:')}'"
        marker = f"{inner} and {clause}" if marker else clause
    own = [value for key, value in sources.items() if normalize_name(key) == name]
    if len(own) > 1:
        raise GateError(f"{MANIFEST}: two tool.uv.sources entries have the same name")
    requirement = Requirement(
        name=name,
        extras=_extras(parsed.extras),
        specifier=parsed.specifier,
        marker=marker,
        source=_declared_source(own[0], where) if own else "",
    )
    return Declared(requirement, table, written or None, where)


def _declared_source(source: object, where: str) -> str:
    """`index`: a direct location cannot be compared offline."""
    if not isinstance(source, dict) or not (
        set(cast("dict[str, object]", source)) <= {"index", "explicit"}
        and "index" in source
    ):
        raise GateError(
            f"{MANIFEST}: the tool.uv.sources entry of {where} cannot be compared "
            f"with {LOCKFILE} offline"
        )
    return "index"


def _recorded(item: object) -> Requirement:
    where = f"{LOCKFILE}: a requirement of the project's metadata"
    entry = _mapping(item, where)
    name, specifier, marker = (
        entry.get("name"),
        entry.get("specifier", ""),
        entry.get("marker", ""),
    )
    if (
        not isinstance(name, str)
        or not isinstance(specifier, str)
        or not isinstance(marker, str)
        or set(entry) - _KNOWN_KEYS
    ):
        raise GateError(f"{where} is unreadable")
    return Requirement(
        name=normalize_name(name),
        extras=_extras(_strings(entry.get("extras"), where)),
        specifier=_specifier(specifier),
        marker=_marker_text(marker),
        source=" ".join(key for key in _SOURCE_KEYS if key in entry),
    )


def _group(groups: dict[str, object], name: str, seen: tuple[str, ...]) -> list[str]:
    """One dependency group with its include-group entries expanded."""
    key = normalize_name(name)
    if key in seen or key not in groups:
        raise GateError(f"{MANIFEST}: a dependency group cannot be resolved")
    where = f"{MANIFEST}: a dependency group"
    found: list[str] = []
    for item in _items(groups[key], where):
        if isinstance(item, str):
            found.append(item)
            continue
        included = _mapping(item, f"{where} entry").get("include-group")
        if not isinstance(included, str):
            raise GateError(f"{where} has an unknown entry")
        found.extend(_group(groups, included, (*seen, key)))
    return found


def _declared_requirements(manifest: dict[str, object]) -> list[Declared]:
    """Every requirement of every table uv locks; GateError for one it cannot compare."""
    project = _mapping(manifest.get("project"), f"{MANIFEST}: project")
    uv = _mapping(_dig(manifest, ("tool", "uv")), f"{MANIFEST}: tool.uv")
    sources = _mapping(uv.get("sources"), f"{MANIFEST}: tool.uv.sources")
    dynamic = _strings(project.get("dynamic"), f"{MANIFEST}: project.dynamic")
    if {"dependencies", "optional-dependencies"} & set(dynamic):
        raise GateError(f"{MANIFEST}: dynamic dependencies cannot be compared offline")
    found: list[Declared] = []

    def add(texts: list[str], table: str, label: str) -> None:
        for number, text in enumerate(texts, start=1):
            where = f"requirement {number} of {label}"
            found.append(_declared(text, table, sources, where))

    label = "project.dependencies"
    add(_strings(project.get("dependencies"), f"{MANIFEST}: {label}"), "", label)
    label = "project.optional-dependencies"
    extras = _mapping(project.get("optional-dependencies"), f"{MANIFEST}: {label}")
    for number, (extra, items) in enumerate(extras.items(), start=1):
        texts = _strings(items, f"{MANIFEST}: {label}")
        add(texts, f"extra:{normalize_name(extra)}", f"{label} table {number}")
    label = "dependency-groups"
    groups = {
        normalize_name(name): items
        for name, items in _mapping(manifest.get(label), f"{MANIFEST}: {label}").items()
    }
    if len(groups) != len(_mapping(manifest.get(label), label)):
        raise GateError(f"{MANIFEST}: two dependency groups have the same name")
    for number, name in enumerate(groups, start=1):
        texts = _group(groups, name, ())
        add(texts, f"group:{name}", f"{label} table {number}")
    label = "tool.uv.dev-dependencies"
    add(
        _strings(uv.get("dev-dependencies"), f"{MANIFEST}: {label}"), "group:dev", label
    )
    label = "tool.uv.constraint-dependencies"
    limits = _strings(uv.get("constraint-dependencies"), f"{MANIFEST}: {label}")
    for number, text in enumerate(limits, start=1):
        _parse(text, f"requirement {number} of {label}")
    return found


def _unlocked_tables(
    manifest: dict[str, object],
    lock: Lock,
    installed: Callable[[str], str | None],
    build_extras: dict[int, frozenset[str]],
) -> list[Finding]:
    """Declared packages uv.lock has no place for, so no license check would see them.

    A build requirement is met only by the installed distribution of that name, at the
    version of a lock record that is active here, when it satisfies the whole specifier.
    """
    findings: list[Finding] = []

    def stale(message: str) -> None:
        findings.append(
            Finding(rule=STALE_RULE, path=MANIFEST, line=None, message=message)
        )

    for names in _FOREIGN_TABLES:
        if _dig(manifest, names):
            stale(f"{'.'.join(names)} is not recorded in {LOCKFILE}")
    records: dict[str, list[LockedPackage]] = {}
    active: set[int] = set()
    for package in lock.packages():
        versions = records.setdefault(normalize_name(package.name), [])
        if package.active:
            versions.append(package)
            active.add(package.index)
    for names in _BUILD_TABLES:
        label = ".".join(names)
        texts = _strings(_dig(manifest, names), f"{MANIFEST}: {label}")
        for number, text in enumerate(texts, start=1):
            where = f"requirement {number} of {label}"
            extras: frozenset[str] = frozenset()
            try:
                parsed = _parse(text, where)
                name = normalize_name(parsed.name)
                extras = frozenset(normalize_name(extra) for extra in parsed.extras)
                matched = [
                    package.index
                    for package in records.get(name, ())
                    if package.version == installed(name)
                    and _allows(parsed.specifier, package.version)
                    and lock.build_extras_met(package.index, extras, active, installed)
                ]
                met = bool(matched)
                if extras and not _is_false(text.partition(";")[2]):
                    for index in matched:
                        build_extras[index] = (
                            build_extras.get(index, frozenset()) | extras
                        )
            except _MalformedError:
                name, met = None, False  # never repaired, never satisfied
            if name is not None and name not in records and not extras:
                stale(f"{where} has no package record in {LOCKFILE}")
            elif not met:
                findings.append(
                    Finding(
                        rule=UNRESOLVED_RULE,
                        path=MANIFEST,
                        line=None,
                        message=f"{where} is not satisfied by a package record "
                        f"in {LOCKFILE}",
                    )
                )
    if _dig(manifest, ("tool", "uv", "extra-build-dependencies")):
        stale(f"tool.uv.extra-build-dependencies is not recorded in {LOCKFILE}")
    return findings


def _recorded_tables(root: Node) -> dict[str, Counter[Requirement]]:
    where = f"{LOCKFILE}: the project's metadata"
    metadata = _mapping(root.table.get("metadata"), where)
    plain = _items(metadata.get("requires-dist"), where)
    tables = {"": Counter(_recorded(item) for item in plain)}
    for name, items in _mapping(metadata.get("requires-dev"), where).items():
        key = f"group:{normalize_name(name)}"
        tables[key] = Counter(_recorded(item) for item in _items(items, where))
    return tables


def _tables(declared: list[Declared]) -> dict[str, Counter[Requirement]]:
    """Declared requirements the way uv records them: extras are in the plain list."""
    tables: dict[str, Counter[Requirement]] = {"": Counter()}
    for item in declared:
        key = item.table if item.table.startswith("group:") else ""
        tables.setdefault(key, Counter())[item.requirement] += 1
    return tables


def _has_edge(lock: Lock, root: Node, item: Declared, active: set[int]) -> bool:
    """True when the project's edges cover one declared requirement.

    The edge must be in the same table and carry the same extras, and one of the records
    it ends at must have a version the requirement allows. A requirement that may be
    active on this platform needs an edge and a record that may be active too.
    """
    wanted = item.requirement
    maybe_active = not _is_false(item.marker)
    for edge in root.edges:
        if edge.table != item.table or normalize_name(edge.name) != wanted.name:
            continue
        if not set(filter(None, wanted.extras.split(","))) <= edge.extras:
            continue
        if maybe_active and _is_false(edge.marker):
            continue
        for index in lock.targets(edge):
            version = lock.nodes[index].version
            if (index in active or not maybe_active) and _allows(
                wanted.specifier, version
            ):
                return True
    return False


def _edge_findings(lock: Lock, root: Node, declared: list[Declared]) -> list[Finding]:
    """Every declared requirement must be an edge of the project in the lock."""
    active = lock.reach(every_edge=False)
    own = normalize_name(root.name)
    extras = {
        item.table.removeprefix("extra:")
        for item in declared
        if item.table.startswith("extra:")
    }
    findings: list[Finding] = []
    for item in declared:
        wanted = item.requirement
        if wanted.name == own:
            # The project's own extras: their requirements are checked one by one.
            covered = set(filter(None, wanted.extras.split(","))) <= extras
        else:
            covered = _has_edge(lock, root, item, active)
        if not covered:
            findings.append(
                Finding(
                    rule=STALE_RULE,
                    path=LOCKFILE,
                    line=root.line,
                    message=f"{item.where} in {MANIFEST} has no matching dependency "
                    "edge and package record",
                )
            )
    return findings


def stale_findings(
    tree: Path,
    lock: Lock,
    installed: Callable[[str], str | None],
    build_extras: dict[int, frozenset[str]] | None = None,
) -> list[Finding]:
    """license.lock_stale: the lock does not record what pyproject.toml declares.

    `installed` gives the version of the installed distribution of a normalized name.
    When supplied, `build_extras` collects requested extras by matching lock record.
    """
    root = lock.root
    loaded = _read_toml(tree / MANIFEST)

    def stale(message: str) -> Finding:
        line = root.line if root else 1
        return Finding(rule=STALE_RULE, path=LOCKFILE, line=line, message=message)

    if loaded is None:
        if root is None:
            return []  # a bare list of packages: each is still license-checked
        return [stale(f"{LOCKFILE} records a project and there is no {MANIFEST}")]
    manifest = loaded[1]
    declared = _declared_requirements(manifest)
    findings = _unlocked_tables(
        manifest, lock, installed, {} if build_extras is None else build_extras
    )
    if root is None:
        if declared:
            message = f"{LOCKFILE} does not record the project of {MANIFEST}"
            findings.append(stale(message))
        return findings
    name = _dig(manifest, ("project", "name"))
    if not isinstance(name, str) or normalize_name(name) != normalize_name(root.name):
        findings.append(stale(f"{LOCKFILE} records another project than {MANIFEST}"))
    wanted, found = _tables(declared), _recorded_tables(root)
    for table in sorted(wanted.keys() | found.keys()):
        where = "dependency-groups" if table else "project dependencies"
        here, there = wanted.get(table, Counter()), found.get(table, Counter())
        for message, count in (
            (f"declared in {MANIFEST} and not recorded", (here - there).total()),
            (f"recorded and not declared in {MANIFEST}", (there - here).total()),
        ):
            if count:
                findings.append(stale(f"{where}: {count} requirements {message}"))
    findings.extend(_edge_findings(lock, root, declared))
    return findings
