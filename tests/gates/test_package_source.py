"""S0-1b T2: a locked package other than the root needs a valid registry source.

A locked package whose record has no usable `source` is license.unresolved: the gate
cannot say where the artifact came from. A valid source is a `registry` key whose value is
a non-empty URL string. Anything else (missing, empty table, empty URL, non-string URL,
an unknown key, or a source that is not a table) is a finding, even when installed
metadata for the same name and version is allowed. The controls keep every valid spelling
green, so the rule cannot over-block.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import GateRun, Repo, gate_findings, gate_result
from s01_support import commit_files, license_result, pyproject_text

from grithstow.gates.models import GateStatus

PACKAGE = "zzsourcedemo"
VERSION = "1.0"
REGISTRY = 'source = { registry = "https://pypi.org/simple" }'

# (case id, the record's source line or None for no line at all)
BAD_SOURCES: tuple[tuple[str, str | None], ...] = (
    ("absent", None),
    ("empty-table", "source = {}"),
    ("empty-url", 'source = { registry = "" }'),
    ("non-string-url", "source = { registry = 1 }"),
    ("list-url", 'source = { registry = ["https://pypi.org/simple"] }'),
    ("unknown-key", 'source = { bogus = "https://pypi.org/simple" }'),
    ("not-a-table", 'source = "https://pypi.org/simple"'),
)
GOOD_SOURCES: tuple[tuple[str, str], ...] = (
    ("pypi", REGISTRY),
    ("other-registry-url", 'source = { registry = "https://example.invalid/simple" }'),
)


def make_installed_dist(site: Path) -> None:
    """An installed copy of PACKAGE 1.0 whose license the policy allows (MIT)."""
    dist = site / f"{PACKAGE}-{VERSION}.dist-info"
    dist.mkdir(parents=True)
    metadata = (
        f"Metadata-Version: 2.1\nName: {PACKAGE}\nVersion: {VERSION}\nLicense: MIT\n"
    )
    (dist / "METADATA").write_text(metadata, encoding="utf-8")


def lock_with_source(source_line: str | None) -> str:
    """uv.lock: the root depends on PACKAGE, and PACKAGE's record has `source_line`."""
    record = [
        "[[package]]",
        f'name = "{PACKAGE}"',
        f'version = "{VERSION}"',
    ]
    if source_line is not None:
        record.append(source_line)
    return (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        f'dependencies = [\n    {{ name = "{PACKAGE}" }},\n]\n\n'
        "[package.metadata]\n"
        f'requires-dist = [{{ name = "{PACKAGE}", specifier = ">=1.0" }}]\n\n'
        + "\n".join(record)
        + "\n"
    )


def commit_project(repo: Repo, source_line: str | None) -> None:
    commit_files(
        repo,
        {
            "pyproject.toml": pyproject_text([f"{PACKAGE}>=1.0"]),
            "uv.lock": lock_with_source(source_line),
        },
    )


@pytest.mark.parametrize(
    ("case", "source_line"), BAD_SOURCES, ids=[case for case, _ in BAD_SOURCES]
)
def test_a_record_without_a_valid_source_is_unresolved(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    case: str,
    source_line: str | None,
) -> None:
    # Hole today: an absent, empty, unknown or malformed source is ignored by the
    # package-index check, and the installed MIT metadata then decides green.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"source-bad-{case}")
    commit_project(repo, source_line)

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    licenses = gate_result(result.report, "licenses")
    assert licenses["status"] != "pass", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.unresolved" in rules, f"rules were {rules}"


@pytest.mark.parametrize(
    ("case", "source_line"), GOOD_SOURCES, ids=[case for case, _ in GOOD_SOURCES]
)
def test_a_record_with_a_registry_url_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    case: str,
    source_line: str,
) -> None:
    # Control: every non-empty registry URL string is a valid source; the installed
    # MIT copy then decides, and nothing is reported as unresolved.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"source-good-{case}")
    commit_project(repo, source_line)

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


# --- S0-1b U1: a registry value must be a plain https URL ---------------------------------
# A non-empty string is not a source. Only https, with a host, and no userinfo, query or
# fragment, and no space around it, is a registry the gate can name. Everything else is
# license.unresolved, even with a matching installed MIT copy.
MALFORMED_REGISTRY: tuple[tuple[str, str], ...] = (
    ("not-a-url", "not a URL"),
    ("bare-scheme", "https://"),
    ("plain-http", "http://pypi.org/simple"),
    ("userinfo", "https://user@host/simple"),
    ("query", "https://host/simple?x=1"),
    ("fragment", "https://host/simple#x"),
    ("leading-space", " https://pypi.org/simple"),
    ("trailing-space", "https://pypi.org/simple "),
    ("file-url", "file:///x"),
    ("ftp-url", "ftp://host"),
)
PLAIN_REGISTRY: tuple[tuple[str, str], ...] = (
    ("pypi", "https://pypi.org/simple"),
    ("port-and-path", "https://host.example:8443/simple"),
)


def registry_line(url: str) -> str:
    return f'source = {{ registry = "{url}" }}'


@pytest.mark.parametrize(
    ("case", "url"), MALFORMED_REGISTRY, ids=[case for case, _ in MALFORMED_REGISTRY]
)
def test_a_registry_value_that_is_not_a_plain_https_url_is_unresolved(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    case: str,
    url: str,
) -> None:
    # Hole today: any non-empty string after strip() is accepted as a registry.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"source-url-{case}")
    commit_project(repo, registry_line(url))

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] != "pass", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.unresolved" in rules, f"url {case!r}: rules were {rules}"


@pytest.mark.parametrize(
    ("case", "url"), PLAIN_REGISTRY, ids=[case for case, _ in PLAIN_REGISTRY]
)
def test_a_plain_https_registry_url_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    case: str,
    url: str,
) -> None:
    # Control: a plain https URL with a host (and optionally a port and path) is a source.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"source-plain-{case}")
    commit_project(repo, registry_line(url))

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


# --- S0-1b V1: the host and the port of a registry URL are validated, not pattern-matched -
# A registry the gate can name is https with a valid ASCII host name or IP literal, a port of
# 1 to 65535 if there is one, and no userinfo, query or fragment. A string that merely looks
# like that (an IPv6 literal that is no address, a port past 65535, a host label that is not
# a label, an escape in the host) is license.unresolved even with a matching MIT copy
# installed. The cases run the license gate in process: the verdict does not depend on bash.
LONG_LABEL = "a" * 64
OKAY_LABEL = "a" * 63
LONG_HOST = ".".join([OKAY_LABEL] * 4)  # 255 characters: over the 253 of a host name

INVALID_HOSTS: tuple[tuple[str, str], ...] = (
    # IPv6 literals that are not addresses, and zone ids
    ("ipv6-short-hex", "https://[abc]/simple"),
    ("ipv6-too-many-groups", "https://[1:2:3:4:5:6:7:8:9]/simple"),
    ("ipv6-triple-colon", "https://[:::1]/simple"),
    ("ipv6-two-double-colons", "https://[1::2::3]/simple"),
    ("ipv6-not-hex", "https://[::g]/simple"),
    ("ipv6-group-too-long", "https://[12345::1]/simple"),
    ("ipv6-dotted-quad-only", "https://[1.2.3.4]/simple"),
    ("ipv6-embedded-v4-out-of-range", "https://[::ffff:1.2.3.256]/simple"),
    ("ipv6-empty-brackets", "https://[]/simple"),
    ("ipv6-unclosed", "https://[::1/simple"),
    ("ipv6-text-after-bracket", "https://[::1]x/simple"),
    ("ipv6-zone-id", "https://[fe80::1%25eth0]/simple"),
    ("ipv6-raw-zone-id", "https://[fe80::1%eth0]/simple"),
    # IPv4 literals that are not addresses
    ("ipv4-octet-256", "https://256.1.1.1/simple"),
    ("ipv4-last-octet-256", "https://1.2.3.256/simple"),
    ("ipv4-all-octets-out-of-range", "https://300.300.300.300/simple"),
    # ports
    ("port-zero", "https://pypi.org:0/simple"),
    ("port-65536", "https://pypi.org:65536/simple"),
    ("port-99999", "https://pypi.org:99999/simple"),
    ("port-six-digits", "https://pypi.org:100000/simple"),
    ("port-empty", "https://pypi.org:/simple"),
    ("port-letters", "https://pypi.org:abc/simple"),
    ("port-digits-then-letter", "https://pypi.org:80a/simple"),
    ("port-negative", "https://pypi.org:-1/simple"),
    ("port-signed", "https://pypi.org:+80/simple"),
    ("port-two-colons", "https://pypi.org:80:81/simple"),
    ("ipv6-port-zero", "https://[::1]:0/simple"),
    ("ipv6-port-99999", "https://[::1]:99999/simple"),
    ("ipv6-port-empty", "https://[::1]:/simple"),
    ("ipv6-port-letters", "https://[::1]:http/simple"),
    # host labels
    ("label-empty-middle", "https://a..b/simple"),
    ("label-empty-first", "https://.pypi.org/simple"),
    ("label-over-63", f"https://{LONG_LABEL}.example/simple"),
    ("host-over-253", f"https://{LONG_HOST}/simple"),
    ("label-underscore", "https://a_b.example/simple"),
    ("label-leading-underscore", "https://_dmarc.example/simple"),
    ("label-leading-hyphen", "https://-a.example/simple"),
    ("label-trailing-hyphen", "https://a-.example/simple"),
    ("label-hyphen-only", "https://-/simple"),
    ("label-inner-leading-hyphen", "https://a.-b.example/simple"),
    ("label-last-trailing-hyphen", "https://a.b-/simple"),
    ("host-empty", "https:///simple"),
    ("host-empty-with-port", "https://:8443/simple"),
    ("host-with-space", "https://py pi.org/simple"),
    ("host-non-ascii", "https://ex" + chr(0xE4) + "mple.org/simple"),
    ("host-fullwidth-dot", "https://pypi" + chr(0xFF0E) + "org/simple"),
    # trailing dots
    ("trailing-dot", "https://pypi.org./simple"),
    ("trailing-dot-with-port", "https://pypi.org.:8443/simple"),
    ("two-trailing-dots", "https://pypi.org../simple"),
    ("only-a-dot", "https://./simple"),
    # userinfo tricks
    ("userinfo-name", "https://user@pypi.org/simple"),
    ("userinfo-password", "https://user:pw@pypi.org/simple"),
    ("userinfo-empty", "https://@pypi.org/simple"),
    ("userinfo-lookalike-host", "https://pypi.org@evil.example/simple"),
    ("userinfo-lookalike-port", "https://pypi.org:443@evil.example/simple"),
    ("userinfo-with-ipv6", "https://user@[::1]/simple"),
    ("userinfo-encoded-at", "https://pypi.org%40evil.example/simple"),
    # backslashes
    ("backslash-after-host", "https://pypi.org\\simple"),
    ("backslash-in-path", "https://pypi.org/sim\\ple"),
    ("backslash-in-scheme", "https:\\\\pypi.org/simple"),
    ("backslash-before-host", "https://\\pypi.org/simple"),
    ("backslash-userinfo", "https://pypi.org\\@evil.example/simple"),
    # percent-encoding in the host
    ("percent-in-host", "https://py%70i.org/simple"),
    ("percent-dot-in-host", "https://pypi%2eorg/simple"),
    ("percent-first-label", "https://%61.example/simple"),
    ("percent-in-ipv6", "https://[%3a%3a1]/simple"),
    ("percent-in-port", "https://pypi.org:%38%30/simple"),
)
VALID_HOSTS: tuple[tuple[str, str], ...] = (
    ("name", "https://pypi.org/simple"),
    ("name-with-port", "https://pypi.org:8443/simple"),
    ("name-with-port-one", "https://pypi.org:1/simple"),
    ("name-with-port-65535", "https://pypi.org:65535/simple"),
    ("single-label", "https://localhost/simple"),
    ("hyphen-inside-label", "https://my-index.example/simple"),
    ("digits-in-label", "https://index2.example/simple"),
    ("numeric-first-label", "https://123.example/simple"),
    ("label-of-63", f"https://{OKAY_LABEL}.example/simple"),
    ("ipv6-loopback-with-port", "https://[::1]:8443/simple"),
    ("ipv6-loopback", "https://[::1]/simple"),
    ("ipv6-documentation-range", "https://[2001:db8::1]/simple"),
    ("ipv6-full", "https://[2001:db8:0:0:0:0:0:1]:8443/simple"),
    ("ipv6-embedded-v4", "https://[::ffff:1.2.3.4]/simple"),
    ("ipv4", "https://127.0.0.1/simple"),
    ("ipv4-with-port", "https://127.0.0.1:8080/simple"),
    ("no-path", "https://pypi.org"),
    ("name-and-percent-in-path", "https://pypi.org/a%20b/simple"),
)


def registry_line_escaped(url: str) -> str:
    """A `source` line with the URL as one TOML basic string, whatever it holds."""
    return f"source = {{ registry = {json.dumps(url)} }}"


def registry_verdict(tmp_path: Path, url: str) -> tuple[GateStatus, list[str]]:
    """Status of the license gate and its rules for one registry value (MIT installed)."""
    files = {
        "pyproject.toml": pyproject_text([f"{PACKAGE}>=1.0"]),
        "uv.lock": lock_with_source(registry_line_escaped(url)),
    }
    result = license_result(tmp_path, files, installed=[(PACKAGE, VERSION)])
    return result.status, [item.rule for item in result.findings]


@pytest.mark.parametrize(
    ("case", "url"), INVALID_HOSTS, ids=[case for case, _ in INVALID_HOSTS]
)
def test_a_registry_with_an_invalid_host_or_port_is_unresolved(
    tmp_path: Path, case: str, url: str
) -> None:
    # Hole today: a pattern accepts any hex-and-colon text in brackets, any five-digit
    # port, any underscore label and any length; the installed MIT copy then decides green.
    status, rules = registry_verdict(tmp_path, url)

    assert status is not GateStatus.PASS, f"{case}: {rules}"
    assert "license.unresolved" in rules, f"{case}: rules were {rules}"


@pytest.mark.parametrize(
    ("case", "url"), VALID_HOSTS, ids=[case for case, _ in VALID_HOSTS]
)
def test_a_registry_with_a_valid_host_and_port_passes(
    tmp_path: Path, case: str, url: str
) -> None:
    # Control: a real host name or IP literal, with or without a port of 1 to 65535.
    status, rules = registry_verdict(tmp_path, url)

    assert status is GateStatus.PASS, f"{case}: rules were {rules}"
    assert rules == []


@pytest.mark.parametrize(
    "url",
    ["https://[abc]/simple", "https://pypi.org:99999/simple"],
    ids=["reviewer-ipv6", "reviewer-port"],
)
def test_the_reviewers_registry_examples_fail_the_licenses_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    url: str,
) -> None:
    # The same two examples through run_all.sh, as the reviewer ran them.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo(f"source-reviewer-{len(url)}")
    commit_project(repo, registry_line_escaped(url))

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] != "pass", result.output
    rules = [item["rule"] for item in gate_findings(result.report, "licenses")]
    assert "license.unresolved" in rules, f"rules were {rules}"


def test_a_loopback_registry_with_a_port_passes_the_licenses_gate(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # Control through run_all.sh: [::1]:8443 is a valid host and port.
    site = tmp_path / "site"
    make_installed_dist(site)
    repo = new_repo("source-loopback")
    commit_project(repo, registry_line_escaped("https://[::1]:8443/simple"))

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []


# --- S0-1b W6: a percent sign in the path starts a two-digit hexadecimal escape ----------
# RFC 3986: pct-encoded = "%" HEXDIG HEXDIG. A bare %, a %G or %GG, a single digit before
# the next character or the end, and a % after a % are not escapes, so the registry value
# is no URL. %2F, %2f, %41 and the other real escapes stay valid, as does a URL with no
# path at all or a plain one. Each case is run in process with MIT installed.
INVALID_ESCAPES: tuple[tuple[str, str], ...] = (
    ("bare-percent-path", "https://pypi.org/%"),
    ("bare-percent-after-name", "https://pypi.org/simple%"),
    ("bare-percent-last-segment", "https://pypi.org/simple/%"),
    ("bare-percent-before-slash", "https://pypi.org/a%/b"),
    ("bare-percent-mid-word", "https://pypi.org/sim%ple"),
    ("g-after-percent", "https://pypi.org/%G"),
    ("two-g-after-percent", "https://pypi.org/%GG"),
    ("lower-case-non-hex", "https://pypi.org/%zz"),
    ("digit-then-g", "https://pypi.org/%2g"),
    ("g-then-digit", "https://pypi.org/%G4"),
    ("one-digit-at-end", "https://pypi.org/%2"),
    ("one-digit-at-end-of-segment", "https://pypi.org/%2/simple"),
    ("one-digit-after-name", "https://pypi.org/simple%2"),
    ("percent-after-percent", "https://pypi.org/%%41"),
    ("two-percents", "https://pypi.org/%%"),
    ("valid-escape-then-bare-percent", "https://pypi.org/%25%"),
    ("sign-in-escape", "https://pypi.org/%-1"),
    ("bare-percent-with-port", "https://pypi.org:8443/%"),
    ("bad-escape-with-ipv6-host", "https://[::1]/%GG"),
    ("bare-percent-deep-segment", "https://pypi.org/a/b/c%/d"),
)
VALID_ESCAPES: tuple[tuple[str, str], ...] = (
    ("upper-case-slash", "https://pypi.org/%2F"),
    ("lower-case-slash", "https://pypi.org/%2f"),
    ("letter", "https://pypi.org/%41"),
    ("mixed-case-hex", "https://pypi.org/%2F%2f%4a%4A"),
    ("escaped-space-in-name", "https://pypi.org/a%20b/simple"),
    ("escaped-percent", "https://pypi.org/%25"),
    ("escaped-percent-then-digits", "https://pypi.org/%2541"),
    ("tilde", "https://pypi.org/%7Euser/simple"),
    ("utf-8-octets", "https://pypi.org/%C3%A4%e4%bd%a0"),
    ("escape-at-end", "https://pypi.org/simple%2F"),
    ("escape-with-port", "https://pypi.org:8443/%41"),
    ("no-path", "https://pypi.org"),
    ("plain-path", "https://pypi.org/simple"),
    ("plain-nested-path", "https://pypi.org/a/b/c"),
    ("plain-trailing-slash", "https://pypi.org/simple/"),
    ("root-path", "https://pypi.org/"),
)


@pytest.mark.parametrize(
    ("case", "url"), INVALID_ESCAPES, ids=[case for case, _ in INVALID_ESCAPES]
)
def test_a_registry_path_with_a_percent_that_is_no_escape_is_unresolved(
    tmp_path: Path, case: str, url: str
) -> None:
    # Hole today: the path pattern lists % among the characters it allows and never
    # looks at what follows it; the installed MIT copy then decides green.
    status, rules = registry_verdict(tmp_path, url)

    assert status is not GateStatus.PASS, f"{case}: {rules}"
    assert "license.unresolved" in rules, f"{case}: rules were {rules}"


@pytest.mark.parametrize(
    ("case", "url"), VALID_ESCAPES, ids=[case for case, _ in VALID_ESCAPES]
)
def test_a_registry_path_with_real_escapes_or_none_passes(
    tmp_path: Path, case: str, url: str
) -> None:
    # Control: a real two-digit escape (either case), no path, and a plain path.
    status, rules = registry_verdict(tmp_path, url)

    assert status is GateStatus.PASS, f"{case}: rules were {rules}"
    assert rules == []
