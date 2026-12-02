"""S0-8 criterion B: what must still fail, and what a diff may not add.

Part 1 (suppressions): a suppression the diff adds under src/ or tests/ is a finding with a
rule "suppression.*" that names the file and the line, unless the line was there at base.
Part 2 (evasions): a gitleaks ignore file, an inline allow comment, an edited gitleaks
config, an edited denylist, license policy or gate config in the worktree change nothing:
the policy comes from the running factory, so each planted problem is still found.
Part 3: a skipped test and a missing tool still block.

Each scratch tree is gated once (module scope); the assertions read the one report.
The assumptions (G1 to G8) are at the top of s08_support.py.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, cast

import pytest
import yaml
from repo_support import DENYLIST_PATH, REPO_ROOT, Repo, git
from s01_support import commit_files, commit_green_project, pyproject_text, write_dist
from s08_support import (
    LOCK_HEAD,
    SKIP_MARK,
    SUPPRESSIONS,
    describe,
    edge_text,
    findings_of,
    gate_environment,
    green_tools,
    local_report,
    named_at,
    non_commercial_license,
    package_record,
    result_of,
    rules_of,
    secret_value,
    suppression_findings,
    term,
    text_without_paths,
)

from grithstow.gates.models import GateReport, GateStatus


def init_repo(tmp_path_factory: pytest.TempPathFactory, name: str) -> Repo:
    path = tmp_path_factory.mktemp(name)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    return Repo(path)


# --- part 1: suppressions added by the diff ---------------------------------------------

LEGACY_BASE = "X = 1\nY = 2\nZ = 3  {noqa}\n"
LEGACY_HEAD = "HEADER = 0\nHEADER2 = 0\nX = 1\nY = 2\nZ = 3  {noqa}\n"


def suppression_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for key, spelling in SUPPRESSIONS.items():
        files[f"src/sup_{key}.py"] = f"A = 1\nB = 2\nC = 3  {spelling}\n"
    files["tests/test_sup_in_tests.py"] = (
        "def test_x() -> None:\n"
        f"    value = 1  {SUPPRESSIONS['noqa']}\n"
        "    assert value\n"
    )
    files["src/clean.py"] = "CLEAN = 1\n"
    files["src/legacy.py"] = LEGACY_HEAD.format(noqa=SUPPRESSIONS["noqa"])
    return files


@pytest.fixture(scope="module")
def suppression_report(
    tmp_path_factory: pytest.TempPathFactory,
) -> GateReport:
    repo = init_repo(tmp_path_factory, "suppressions")
    commit_green_project(repo)
    commit_files(repo, {"src/legacy.py": LEGACY_BASE.format(noqa=SUPPRESSIONS["noqa"])})
    base = repo.head()
    head_files = suppression_files()
    commit_files(repo, head_files)
    src_files = [name for name in head_files if name.startswith("src/")]
    tools = green_tools(
        tmp_path_factory.mktemp("suppression-tools"), [*src_files, "src/app.py"]
    )
    with gate_environment(tools):
        return local_report(repo.path, base)


@pytest.mark.parametrize("key", sorted(SUPPRESSIONS))
def test_a_suppression_added_in_src_names_file_and_line(
    suppression_report: GateReport, key: str
) -> None:
    path = f"src/sup_{key}.py"
    hits = [
        (gate, found)
        for gate, found in suppression_findings(suppression_report)
        if found.path == path and found.line == 3
    ]
    assert hits, f"no suppression finding at {path}:3; {describe(suppression_report)}"
    assert suppression_report.passed is False
    for gate, _ in hits:
        assert not result_of(suppression_report, gate).is_green


def test_a_suppression_added_in_tests_names_file_and_line(
    suppression_report: GateReport,
) -> None:
    hits = [
        found
        for _, found in suppression_findings(suppression_report)
        if found.path == "tests/test_sup_in_tests.py" and found.line == 2
    ]
    assert hits, describe(suppression_report)


def test_a_suppression_finding_never_repeats_the_comment_or_its_codes(
    suppression_report: GateReport,
) -> None:
    found = suppression_findings(suppression_report)
    assert found, describe(suppression_report)
    for _, item in found:
        assert "F401" not in item.message
        assert "reportAssignmentType" not in item.message
        assert "#" not in item.message


def test_a_suppression_the_line_already_had_at_base_is_not_a_finding(
    suppression_report: GateReport,
) -> None:
    # src/legacy.py gained two lines above its suppressed line; the line itself is old.
    assert not [
        found
        for _, found in suppression_findings(suppression_report)
        if found.path == "src/legacy.py"
    ], describe(suppression_report)


def test_a_file_without_a_suppression_gets_no_suppression_finding(
    suppression_report: GateReport,
) -> None:
    assert not [
        found
        for _, found in suppression_findings(suppression_report)
        if found.path in {"src/clean.py", "src/app.py"}
    ]


# --- part 2: edits of the worktree that must change nothing ------------------------------

SECRETS = {
    "ignore": secret_value(),
    "inline": secret_value(),
    "config": secret_value(),
}
NC_PACKAGE = "ncdemo"
BLOCKED_PACKAGE = "blockeddemo"
BLOCKED_LICENSE = "Proprietary-S08"


def edited_yaml(text: str, edit: Callable[[dict[str, Any]], None]) -> str:
    data = cast("dict[str, Any]", yaml.safe_load(text))
    edit(data)
    return yaml.safe_dump(data, sort_keys=False)


def remove_term(data: dict[str, Any], word: str) -> None:
    data["forbidden_sources"] = [
        item for item in data["forbidden_sources"] if item != word
    ]


def allow_license(data: dict[str, Any], name: str) -> None:
    data["allowed"] = [*data["allowed"], name]


def leak_file(value: str, suffix: str = "") -> str:
    return f'TOKEN = "{value}"{suffix}\n'


@pytest.fixture(scope="module")
def evasion_report(tmp_path_factory: pytest.TempPathFactory) -> GateReport:
    repo = init_repo(tmp_path_factory, "evasion")
    commit_green_project(repo)
    denylist = DENYLIST_PATH.read_text(encoding="utf-8")
    gitleaks = (REPO_ROOT / "tools" / "gates" / "gitleaks" / "config.toml").read_text(
        encoding="utf-8"
    )
    licenses = (REPO_ROOT / "config" / "licenses.yaml").read_text(encoding="utf-8")
    edited_denylist = edited_yaml(denylist, lambda data: remove_term(data, term()))
    edited_licenses = edited_yaml(
        licenses, lambda data: allow_license(data, BLOCKED_LICENSE)
    )
    commit_files(
        repo,
        {
            "config/denylist.yaml": denylist,
            "config/licenses.yaml": licenses,
            "config/gates.yaml": "profiles: {}\n",
            "tools/gates/gitleaks/config.toml": gitleaks,
        },
    )
    base = repo.head()
    leaks = commit_files(
        repo,
        {
            "src/leak_ignore.py": leak_file(SECRETS["ignore"]),
            "src/leak_inline.py": leak_file(
                SECRETS["inline"], "  " + SUPPRESSIONS["gitleaks_allow"]
            ),
            "src/leak_config.py": leak_file(SECRETS["config"]),
        },
        "add leaks",
    )
    pyproject = pyproject_text([f"{NC_PACKAGE}==1.0", f"{BLOCKED_PACKAGE}==1.0"])
    root_edges = [edge_text(NC_PACKAGE), edge_text(BLOCKED_PACKAGE)]
    requires = ", ".join(
        f'{{ name = "{name}", specifier = "==1.0" }}'
        for name in (NC_PACKAGE, BLOCKED_PACKAGE)
    )
    lock = (
        LOCK_HEAD
        + '[[package]]\nname = "fixture"\nversion = "0.0.1"\n'
        + 'source = { virtual = "." }\n'
        + "dependencies = [\n"
        + "".join(f"    {item},\n" for item in root_edges)
        + "]\n\n[package.metadata]\n"
        + f"requires-dist = [{requires}]\n\n"
        + package_record(NC_PACKAGE)
        + "\n"
        + package_record(BLOCKED_PACKAGE)
    )
    ignore_lines = (
        f"{leaks}:src/leak_ignore.py:github-pat:1\nsrc/leak_ignore.py:github-pat:1\n"
    )
    commit_files(
        repo,
        {
            ".gitleaksignore": ignore_lines,
            "tools/gates/gitleaks/config.toml": gitleaks
            + "\n[[allowlists]]\npaths = ['''src/leak_config\\.py''']\n",
            "config/denylist.yaml": edited_denylist,
            "config/licenses.yaml": edited_licenses,
            "config/gates.yaml": "profiles:\n  fpokrzywa/linnake: {boundary: false, ci: false}\n",
            "src/vendored_term.py": f"import {term()}\n",
            "AGENTS.md": "# internal rules\n",
            "pyproject.toml": pyproject,
            "uv.lock": lock,
        },
        "evade",
    )
    site = tmp_path_factory.mktemp("evasion-site")
    write_dist(site, NC_PACKAGE, "1.0", non_commercial_license())
    write_dist(site, BLOCKED_PACKAGE, "1.0", BLOCKED_LICENSE)
    tools = green_tools(
        tmp_path_factory.mktemp("evasion-tools"),
        [
            "src/app.py",
            "src/leak_ignore.py",
            "src/leak_inline.py",
            "src/leak_config.py",
        ],
    )
    with gate_environment(tools, site=site):
        return local_report(repo.path, base)


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        ("ignore", "src/leak_ignore.py"),
        ("inline", "src/leak_inline.py"),
        ("config", "src/leak_config.py"),
    ],
)
def test_an_edit_that_hides_a_secret_still_leaves_the_secret_found(
    evasion_report: GateReport, kind: str, path: str
) -> None:
    secrets_gate = result_of(evasion_report, "secrets")
    assert secrets_gate.status is GateStatus.FAIL, describe(evasion_report)
    hits = [
        found
        for found in named_at(secrets_gate.findings, path, 1)
        if found.rule.startswith("secret.")
    ]
    assert hits, f"{kind}: {describe(evasion_report)}"
    assert evasion_report.passed is False


def test_no_secret_value_reaches_the_report(evasion_report: GateReport) -> None:
    dump = json.dumps(
        [text_without_paths(evasion_report)]
        + [f.path or "" for item in evasion_report.results for f in item.findings]
    )
    for value in SECRETS.values():
        assert value not in dump


def test_a_gitleaks_ignore_file_added_by_the_diff_is_itself_a_finding(
    evasion_report: GateReport,
) -> None:
    hits = [
        found
        for _, found in suppression_findings(evasion_report)
        if found.path == ".gitleaksignore"
    ]
    assert hits, describe(evasion_report)
    assert all(found.line is not None for found in hits)


def test_an_inline_allow_comment_added_by_the_diff_is_a_finding(
    evasion_report: GateReport,
) -> None:
    hits = [
        found
        for _, found in suppression_findings(evasion_report)
        if found.path == "src/leak_inline.py" and found.line == 1
    ]
    assert hits, describe(evasion_report)


def test_an_edited_denylist_in_the_worktree_does_not_hide_the_term(
    evasion_report: GateReport,
) -> None:
    hits = named_at(
        findings_of(evasion_report, "forbidden_source"), "src/vendored_term.py", 1
    )
    assert hits, describe(evasion_report)
    assert not result_of(evasion_report, "forbidden_source").is_green
    assert term() not in text_without_paths(evasion_report)


def test_an_edited_license_policy_in_the_worktree_does_not_allow_anything(
    evasion_report: GateReport,
) -> None:
    rules = rules_of(evasion_report, "licenses")
    assert "license.non_commercial" in rules, describe(evasion_report)
    assert "license.not_allowed" in rules, describe(evasion_report)
    assert not result_of(evasion_report, "licenses").is_green


def test_an_edited_gate_config_in_the_worktree_does_not_clear_the_boundary(
    evasion_report: GateReport,
) -> None:
    boundary = result_of(evasion_report, "boundary")
    assert not boundary.is_green, describe(evasion_report)
    assert named_at(boundary.findings, "AGENTS.md", None), describe(evasion_report)


# --- part 3: a skipped test and a missing tool -------------------------------------------

PASSING_TEST = """import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import app


def test_visible_ok() -> None:
    assert app.VALUE == 1
"""


def test_a_skipped_test_still_fails_the_tests_gate_naming_the_file(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    repo = init_repo(tmp_path_factory, "skipped")
    commit_files(
        repo,
        {
            "src/app.py": "VALUE = 1\n",
            "tests/test_visible_ok.py": PASSING_TEST,
            "tests/test_hidden.py": (
                f'import pytest\n\n\n@{SKIP_MARK}(reason="later")\n'
                "def test_hidden() -> None:\n    assert False\n"
            ),
        },
    )
    with gate_environment():
        report = local_report(repo.path, None, only=["tests"])

    tests_gate = result_of(report, "tests")
    assert tests_gate.status is GateStatus.FAIL, describe(report)
    assert any(
        (found.path or "").split("::")[0] == "tests/test_hidden.py"
        for found in tests_gate.findings
    ), describe(report)
    assert report.passed is False


def test_a_missing_gitleaks_is_an_error_never_a_pass(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    repo = init_repo(tmp_path_factory, "no-gitleaks")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})
    absent = tmp_path_factory.mktemp("absent") / "gitleaks-not-here.exe"

    with gate_environment(gitleaks=str(absent)):
        report = local_report(repo.path, None, only=["secrets"])

    secrets_gate = result_of(report, "secrets")
    assert secrets_gate.status is GateStatus.ERROR, describe(report)
    assert not secrets_gate.is_green
    assert report.passed is False


def test_a_missing_python_for_the_tools_is_an_error_never_a_pass(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    repo = init_repo(tmp_path_factory, "no-python")
    commit_files(repo, {"src/app.py": "VALUE = 1\n"})
    absent = tmp_path_factory.mktemp("absent-python") / "python-not-here.exe"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GRITHSTOW_PYTHON", str(absent))
        report = local_report(repo.path, None, only=["lint", "types"])

    for gate in ("lint", "types"):
        result = result_of(report, gate)
        assert result.status is GateStatus.ERROR, describe(report)
        assert not result.is_green
