"""Forbidden-source gate (docs/contracts/forbidden-source-scan.md).

Terms and exemptions come from the running factory's config/denylist.yaml, never
from the tree under test. The scan set is every file of HEAD, as git stores it, plus
every untracked, not ignored file. In a product repo with a base it is what HEAD has and
the base has not. Messages say which term, entry or line by number, never what it says.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import time
import tomllib
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from grithstow import __version__
from grithstow.gates.checkout import Workspace, printable_path
from grithstow.gates.decoding import decode_texts
from grithstow.gates.matching import matching_terms, term_digest, term_parts
from grithstow.gates.models import Finding, GateError, GateResult, GateStatus

GATE_TOOL = "grithstow.forbidden_source"

# The bootstrap exemption list (contract table, 2026-11-28, NH-fix): path and the first 12
# hex characters of the line's SHA-256. Used when a base has no exemption list.
BASELINE_EXEMPTIONS: tuple[tuple[str, str], ...] = (
    ("AGENTS.md", "bc97385fb3af"),
    ("ORCHESTRATOR.md", "ce280c1dcc2a"),
    ("config/denylist.yaml", "e04ee199aa70"),
    ("docs/QA_GATES.md", "652e3e07cb1c"),
    ("docs/build/Grithstow_Build_Prompts.md", "ce280c1dcc2a"),
    ("docs/build/Grithstow_Build_Prompts.md", "bc97385fb3af"),
    ("docs/build/Grithstow_Build_Prompts.md", "e04ee199aa70"),
    ("docs/build/Grithstow_Build_Prompts.md", "652e3e07cb1c"),
)
EXEMPTABLE_PATHS: frozenset[str] = frozenset(path for path, _ in BASELINE_EXEMPTIONS)
DENYLIST = "config/denylist.yaml"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IGNORED_KEYS = frozenset(
    {"hash", "hashes", "integrity", "sha256", "sha512", "checksum", "checksums"}
)
_HASH_OPTION = re.compile(r"\s--hash=\S+")
_PACKAGE_JSON_SECTIONS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
    "overrides",
    "resolutions",
)

_SUPPRESSIONS = re.compile(
    r"\x23\s*(?:noqa\b|flake8\s*:\s*noqa\b|type\s*:\s*ignore\b|"
    r"ruff\s*:\s*(?:noqa|disable|ignore|file-ignore)\b|fmt\s*:\s*(?:off|skip)\b|"
    r"pyright\s*:\s*(?:ignore\b|basic\b|(?:\w+(?:\s*=\s*\w+)?\s*,\s*)*"
    r"report\w+\s*=\s*(?:false|none|warning|information)\b)|"
    r"pragma(?:\s*:\s*|\s+)no\s*cover\b|pragma:\s*no\s+branch\b|nosec\b)|"
    r"(?:\x23|//|/\*|<!--)\s*gitleaks:\s*allow\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Exemption:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class Denylist:
    terms: tuple[str, ...]
    licenses: tuple[str, ...]
    exemptions: tuple[Exemption, ...]
    has_exemption_list: bool
    invalid: tuple[str, ...]
    digests: tuple[str, ...] = ()


def _as_list(value: object) -> list[object]:
    if isinstance(value, list):
        return list(cast("list[object]", value))
    return []


def _as_dict(value: object) -> dict[str, object] | None:
    if isinstance(value, dict):
        return cast("dict[str, object]", value)
    return None


def parse_denylist(data: object) -> Denylist:
    mapping = _as_dict(data)
    if mapping is None:
        raise GateError("config/denylist.yaml is not a mapping")
    terms = tuple(str(item) for item in _as_list(mapping.get("forbidden_sources")))
    raw_digests = mapping.get("forbidden_source_digests", [])
    if not isinstance(raw_digests, list):
        raise GateError("forbidden_source_digests must be a list")
    digests: list[str] = []
    for number, item in enumerate(cast("list[object]", raw_digests), start=1):
        if not isinstance(item, str) or not _SHA256.fullmatch(item):
            raise GateError(
                f"forbidden source digest {number} is not lowercase SHA-256"
            )
        digests.append(item)
    licenses = tuple(str(item) for item in _as_list(mapping.get("forbidden_licenses")))
    exemptions: list[Exemption] = []
    invalid: list[str] = []
    for number, item in enumerate(_as_list(mapping.get("exemptions")), start=1):
        entry = _as_dict(item)
        if entry is None:
            invalid.append(f"exemption {number} is not a mapping")
            continue
        path, digest = entry.get("path"), entry.get("sha256")
        if not isinstance(path, str) or not isinstance(digest, str):
            invalid.append(f"exemption {number} needs a path and a sha256")
            continue
        exemptions.append(Exemption(path=path, sha256=digest.lower()))
    return Denylist(
        terms=terms,
        digests=tuple(digests),
        licenses=licenses,
        exemptions=tuple(exemptions),
        has_exemption_list="exemptions" in mapping,
        invalid=tuple(invalid),
    )


def _parse_yaml(raw: bytes, label: str) -> object:
    """Parsed YAML. The error gives the line at most: a parser quotes what it read."""
    try:
        return cast("object", yaml.safe_load(raw.decode("utf-8")))
    except yaml.MarkedYAMLError as exc:
        line = f" (line {exc.problem_mark.line + 1})" if exc.problem_mark else ""
        raise GateError(f"{label} is not valid YAML{line}") from None
    except (yaml.YAMLError, ValueError, RecursionError):
        raise GateError(f"{label} is not valid YAML") from None


def read_config(factory_root: Path, name: str) -> object:
    """A YAML file of the running factory's config folder."""
    label = f"config/{name}"
    try:
        raw = (factory_root / "config" / name).read_bytes()
    except OSError as exc:
        raise GateError(f"cannot read {label} ({type(exc).__name__})") from exc
    return _parse_yaml(raw, label)


def load_denylist(factory_root: Path) -> Denylist:
    return parse_denylist(read_config(factory_root, "denylist.yaml"))


def line_digest(line: str) -> str:
    return hashlib.sha256(line.rstrip().encode("utf-8")).hexdigest()


def _locate(lines: list[str], needle: str) -> int:
    for number, line in enumerate(lines, start=1):
        if needle in line:
            return number
    return 1


def _strings(value: object, *, keys: bool = False) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in cast("list[object]", value):
            yield from _strings(item, keys=keys)
    elif isinstance(value, dict):
        for key, item in cast("dict[object, object]", value).items():
            if str(key).lower() in _IGNORED_KEYS:
                continue
            if keys:
                yield str(key)
            yield from _strings(item, keys=keys)


def config_value(data: object, *names: str) -> object:
    current: object = data
    for name in names:
        mapping = _as_dict(current)
        if mapping is None:
            return None
        current = mapping.get(name)
    return current


def _pyproject_strings(data: object) -> Iterator[str]:
    yield from _strings(config_value(data, "project", "dependencies"))
    yield from _strings(config_value(data, "project", "optional-dependencies"))
    yield from _strings(config_value(data, "dependency-groups"))
    yield from _strings(config_value(data, "build-system", "requires"))
    yield from _strings(config_value(data, "tool", "uv", "dev-dependencies"))
    yield from _strings(config_value(data, "tool", "uv", "sources"), keys=True)
    yield from _strings(config_value(data, "tool", "poetry", "dependencies"), keys=True)
    yield from _strings(config_value(data, "tool", "poetry", "group"), keys=True)


def _dependency_lines(
    name: str, lines: list[str], *, force: bool = False
) -> list[tuple[int, str]]:
    if not (
        force
        or fnmatch.fnmatch(name, "requirements*.txt")
        or name in ("yarn.lock", "pnpm-lock.yaml", "Pipfile.lock")
    ):
        return []
    found: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        cleaned = _HASH_OPTION.sub("", line).strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        if re.match(r"^\W*(integrity|checksum|sha\d+)\b", cleaned, re.IGNORECASE):
            continue
        found.append((number, cleaned))
    return found


def dependency_strings(rel: str, lines: list[str]) -> list[tuple[int, str]]:
    """(line, dependency string) pairs for a recognized manifest or lockfile."""
    name = rel.rsplit("/", 1)[-1]
    text = "\n".join(lines)
    strings: list[str]
    try:
        if name == "pyproject.toml":
            strings = list(_pyproject_strings(tomllib.loads(text)))
        elif name.endswith(".lock") and name != "yarn.lock":
            strings = list(_strings(tomllib.loads(text)))
        elif name == "package.json":
            data = cast("object", json.loads(text))
            strings = []
            for section in _PACKAGE_JSON_SECTIONS:
                strings.extend(_strings(config_value(data, section), keys=True))
        elif name in ("package-lock.json", "npm-shrinkwrap.json"):
            strings = list(_strings(cast("object", json.loads(text)), keys=True))
        else:
            return _dependency_lines(name, lines)
    except (tomllib.TOMLDecodeError, json.JSONDecodeError):
        return _dependency_lines(name, lines, force=True)
    return [(_locate(lines, item), item) for item in strings]


def describe_terms(indexes: list[int], total: int, what: str) -> str:
    """`term 2 of 4` for one term, `terms 1, 2 of 4` for several; no term text."""
    numbers = sorted(index + 1 for index in set(indexes))
    if len(numbers) == 1:
        return f"{what} matches term {numbers[0]} of {total}"
    return f"{what} matches terms {', '.join(map(str, numbers))} of {total}"


def _dependency_findings(
    rel: str,
    lines: list[str],
    terms: tuple[tuple[str, ...], ...],
    digests: tuple[str, ...],
) -> list[Finding]:
    total = len(terms) + len(digests)
    by_line: dict[int, set[int]] = {}
    for number, dependency in dependency_strings(rel, lines):
        for index in matching_terms(dependency, terms, digests=digests):
            by_line.setdefault(number, set()).add(index)
    return [
        Finding(
            rule="forbidden_source.dependency",
            path=printable_path(rel),
            line=number,
            message=describe_terms(sorted(hits), total, "dependency"),
        )
        for number, hits in sorted(by_line.items())
    ]


class Baseline:
    """What the base commit of a product repo already had, so it is not a finding.

    The two trees are compared, not the commits between them. A file is matched by its
    path: a renamed file counts as new, so all its lines are added.
    """

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        snapshot = workspace.snapshot
        base = workspace.base_files()
        # Only tracked files: an untracked one is always scanned whole.
        tracked = {entry.path: entry.sha for entry in snapshot.entries}
        self._files = {path: base[path] for path in tracked if path in base}
        self._unchanged = {
            path for path, sha in self._files.items() if tracked[path] == sha
        }

    def is_unchanged(self, rel: str) -> bool:
        return rel in self._unchanged

    def has_path(self, rel: str) -> bool:
        return rel in self._files

    def added(self, rel: str, encoding: str, text: str, hits: set[int]) -> set[int]:
        """The lines of `hits` that the base file, read the same way, has not."""
        workspace = self._workspace
        sha = self._files.get(rel)
        if sha is None:
            return hits
        data = workspace.git.blobs(workspace.snapshot.root, [sha])[sha]
        # A line is added only if no reading of the base has it. HEAD's encoding picks
        # none of them: a file that changed byte order (UTF-16 little to big endian) or
        # became UTF-16, or went from ASCII to Latin-1, is read every way it could be.
        befores = [text for _, text in decode_texts(data)]
        if encoding == "latin-1":
            befores.append(data.decode("latin-1"))
        added = set(hits)
        for before in befores:
            added &= workspace.added_lines(before, text)
        return added


def scan_files(
    files: Iterable[tuple[str, bytes]],
    terms: tuple[tuple[str, ...], ...],
    exempt: Counter[tuple[str, str]],
    baseline: Baseline | None = None,
    *,
    digests: tuple[str, ...] = (),
) -> list[Finding]:
    """Word, path and dependency findings.

    `exempt` counts the (path, line digest) occurrences that may stay: one exemption
    covers one occurrence, in whichever encoding the line is read, and a second one is a
    finding. Used-up occurrences are subtracted, so what is left when the scan ends
    matched no line.
    """
    total = len(terms) + len(digests)
    findings: list[Finding] = []
    for rel, data in files:
        if baseline is not None and baseline.is_unchanged(rel):
            continue
        shown = printable_path(rel)
        in_path = sorted(
            {
                i
                for part in rel.split("/")
                for i in matching_terms(part, terms, digests=digests)
            }
        )
        if in_path and not (baseline is not None and baseline.has_path(rel)):
            findings.append(
                Finding(
                    rule="forbidden_source.path",
                    path=shown,
                    line=None,
                    message=describe_terms(in_path, total, "path component"),
                )
            )
        found: dict[Finding, None] = {}
        for encoding, text in decode_texts(data):
            lines = text.split("\n")
            hits = {
                number: terms_hit
                for number, line in enumerate(lines, start=1)
                if (terms_hit := matching_terms(line, terms, digests=digests))
            }
            reported = set(hits)
            if baseline is not None and hits:
                reported = baseline.added(rel, encoding, text, reported)
            for number in sorted(reported):
                key = (rel, line_digest(lines[number - 1]))
                if exempt[key] > 0:
                    exempt[key] -= 1
                    continue
                word = Finding(
                    rule="forbidden_source.word",
                    path=shown,
                    line=number,
                    message=describe_terms(hits[number], total, "line"),
                )
                found[word] = None
            for dependency in _dependency_findings(rel, lines, terms, digests):
                found[dependency] = None
        findings.extend(found)
    return findings


def exemption_budget(
    policy: Denylist,
) -> tuple[Counter[tuple[str, str]], list[Finding]]:
    """The occurrences the list allows, and findings for entries it may not have."""
    budget: Counter[tuple[str, str]] = Counter()
    findings: list[Finding] = []

    def bad(message: str) -> None:
        findings.append(
            Finding(
                rule="forbidden_source.exemption",
                path=DENYLIST,
                line=None,
                message=message,
            )
        )

    for message in policy.invalid:
        bad(message)
    for number, entry in enumerate(policy.exemptions, start=1):
        if entry.path not in EXEMPTABLE_PATHS or not _SHA256.match(entry.sha256):
            bad(f"exemption {number} of the valid entries is not allowed")
        elif budget[(entry.path, entry.sha256)]:
            bad(f"exemption {number} of the valid entries is listed twice")
        else:
            budget[(entry.path, entry.sha256)] = 1
    return budget, findings


def stale_findings(left: Counter[tuple[str, str]]) -> list[Finding]:
    return [
        Finding(
            rule="forbidden_source.exemption_stale",
            path=path,
            line=None,
            message="stale exemption: no line of this file matches",
        )
        for (path, _digest), count in sorted(left.items())
        if count > 0
    ]


def _matches_baseline(entries: tuple[Exemption, ...]) -> bool:
    if len(entries) != len(BASELINE_EXEMPTIONS):
        return False
    remaining = list(BASELINE_EXEMPTIONS)
    for entry in entries:
        for candidate in remaining:
            if entry.path == candidate[0] and entry.sha256.startswith(candidate[1]):
                remaining.remove(candidate)
                break
        else:
            return False
    return not remaining


def _load_denylist_bytes(raw: bytes | None, label: str) -> Denylist | None:
    if raw is None:
        return None
    return parse_denylist(_parse_yaml(raw, f"{label} {DENYLIST}"))


def weakened_findings(
    head: Denylist | None, base: Denylist | None, *, factory: bool
) -> list[Finding]:
    """`denylist.weakened`: a removed term or license pattern, or a new exemption."""
    findings: list[Finding] = []

    def weak(message: str) -> None:
        findings.append(
            Finding(
                rule="denylist.weakened",
                path=DENYLIST,
                line=None,
                message=message,
            )
        )

    head_terms: set[str] = {item.casefold() for item in head.terms} if head else set()
    head_licenses: set[str] = (
        {item.casefold() for item in head.licenses} if head else set()
    )
    if base is not None:
        head_digests: set[str] = set(head.digests) if head else set()
        total = len(base.terms) + len(base.digests)
        for index, term in enumerate(base.terms, start=1):
            if term.casefold() in head_terms:
                continue
            if (
                head_digests
                and len(term_parts(term)) == 1
                and term_digest(term) in head_digests
            ):
                continue
            weak(f"forbidden term {index} of {total} was removed")
        for index, digest in enumerate(base.digests, start=len(base.terms) + 1):
            if digest not in head_digests:
                weak(f"forbidden term {index} of {total} was removed")
        for index, pattern in enumerate(base.licenses, start=1):
            if pattern.casefold() not in head_licenses:
                total = len(base.licenses)
                weak(f"forbidden license pattern {index} of {total} was removed")

    head_entries = head.exemptions if head else ()
    if base is not None and base.has_exemption_list:
        known = {(entry.path, entry.sha256) for entry in base.exemptions}
        for number, entry in enumerate(head_entries, start=1):
            if (entry.path, entry.sha256) not in known:
                weak(f"exemption {number} of {len(head_entries)} was added")
    elif factory:
        if not _matches_baseline(head_entries):
            rows = len(BASELINE_EXEMPTIONS)
            weak(f"exemption list does not equal the {rows} bootstrap rows")
    elif head_entries:
        weak("product repos have no exemptions")
    return findings


def run_forbidden_source(
    workspace: Workspace, factory_root: Path, *, factory: bool
) -> GateResult:
    """Scan one snapshot. `factory` comes from the caller, never from the tree."""
    started = time.monotonic()
    findings: list[Finding] = []
    status = GateStatus.PASS
    detail = ""
    snapshot = workspace.snapshot
    try:
        policy = load_denylist(factory_root)
        digests = policy.digests
        if not (policy.terms or digests):
            raise GateError("config/denylist.yaml lists no forbidden sources")
        terms = tuple(term_parts(term) for term in policy.terms)
        if not all(terms):
            raise GateError("config/denylist.yaml has a forbidden source without words")
        budget: Counter[tuple[str, str]] = Counter()
        if factory:
            budget, findings = exemption_budget(policy)
        baseline = None
        if workspace.base_sha and not factory:
            baseline = Baseline(workspace)
        total = len(terms) + len(digests)
        findings.extend(
            scan_files(snapshot.files(), terms, budget, baseline, digests=digests)
        )
        findings.extend(stale_findings(budget))
        if workspace.base_sha:
            findings.extend(
                suppression_findings(workspace, baseline or Baseline(workspace))
            )
        if workspace.base_sha or not factory:
            indexes: set[int] = set()
            existing = {
                item.path for item in findings if item.rule == "forbidden_source.path"
            }
            for path, data in workspace.change_metadata():
                if path is None:
                    if not factory:
                        indexes.update(
                            matching_terms(
                                data.decode("utf-8", "replace"), terms, digests=digests
                            )
                        )
                    continue
                hits = {
                    i
                    for part in path.split("/")
                    for i in matching_terms(part, terms, digests=digests)
                }
                shown = printable_path(path)
                if hits and shown not in existing:
                    findings.append(
                        Finding(
                            rule="forbidden_source.path",
                            path=shown,
                            line=None,
                            message=describe_terms(
                                sorted(hits), total, "path component"
                            ),
                        )
                    )
                    existing.add(shown)
            if indexes:
                findings.append(
                    Finding(
                        rule="forbidden_source.commit",
                        path=None,
                        line=None,
                        message=describe_terms(
                            sorted(indexes), total, "change metadata"
                        ),
                    )
                )
        if workspace.base_sha:
            base = _load_denylist_bytes(
                workspace.git.blob_at(snapshot.root, workspace.base_sha, DENYLIST),
                "base",
            )
            head = _load_denylist_bytes(snapshot.content(DENYLIST), "head")
            findings.extend(weakened_findings(head, base, factory=factory))
        if findings:
            status = GateStatus.FAIL
        count = len(snapshot.entries) + len(snapshot.untracked)
        detail = f"{count} files scanned"
        if workspace.base_sha:
            previous = workspace.base_files()
            current = {item.path: item.sha for item in snapshot.entries}
            protected = (
                "config/denylist.yaml",
                "config/licenses.yaml",
                "config/gates.yaml",
                "src/grithstow/gates/",
                "tools/gates/",
                "tools/hooks/",
                ".github/",
            )
            changed = {
                path
                for path in previous.keys() | current.keys()
                if previous.get(path) != current.get(path)
            }
            risk_paths = [
                item
                for item in protected
                if any(
                    path.startswith(item) if item.endswith("/") else path == item
                    for path in changed
                )
            ]
            if risk_paths:
                detail += "; risk HIGH: " + ", ".join(risk_paths)
    except GateError as exc:
        status = GateStatus.ERROR
        detail = str(exc)
        findings.extend(exc.findings)
    return GateResult(
        gate="forbidden_source",
        status=status,
        tool=GATE_TOOL,
        tool_version=__version__,
        seconds=time.monotonic() - started,
        findings=tuple(findings),
        detail=detail,
    )


def suppression_findings(workspace: Workspace, baseline: Baseline) -> list[Finding]:
    findings: dict[Finding, None] = {}
    for path, data in workspace.snapshot.tracked():
        if baseline.is_unchanged(path):
            continue
        ignore_file = path.rsplit("/", 1)[-1].casefold() == ".gitleaksignore"
        readings = decode_texts(data)
        if ignore_file:
            encoding, text = readings[0]
            lines = {
                line for line, value in enumerate(text.split("\n"), 1) if value.strip()
            }
            added: set[int] = (
                baseline.added(path, encoding, text, lines) if lines else set()
            )
            for line in sorted(added) or ([None] if lines else []):
                item = Finding(
                    rule="suppression.ignore_file",
                    path=printable_path(path),
                    line=line,
                    message="a scanner ignore file was added or changed",
                )
                findings[item] = None
        for encoding, text in readings:
            hits = {
                line
                for line, value in enumerate(text.split("\n"), 1)
                if _SUPPRESSIONS.search(value)
            }
            if hits:
                for line in sorted(baseline.added(path, encoding, text, hits)):
                    item = Finding(
                        rule="suppression.directive",
                        path=printable_path(path),
                        line=line,
                        message="a suppression directive was added",
                    )
                    findings[item] = None
    return list(findings)
