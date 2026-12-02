"""S0-8 criterion C: the boundary gate (stage local) and the commit/branch-name scan.

In a product-profile project (linnake) a diff that adds a factory file is refused and the
finding names the path. For the factory itself the gate is not_applicable, with a reason.
Commit messages, branch names and added file names that carry a denylisted term or a
secret are findings, and the text of a message or branch is never printed.

Assumptions (s08_support.py, G1 to G4 and G8): run_gates in process, project passed by
name, rule prefixes only ("boundary.", "forbidden_source.commit", "secret."). Where the
contract does not say which gate holds a commit or branch finding, the tests accept
secrets, forbidden_source or boundary. grithstow.gates.boundary.run_boundary is not called
directly: the report is the interface.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from repo_support import Repo, git
from s01_support import commit_files, commit_green_project
from s08_support import (
    FACTORY_PROJECT,
    LOCAL_GATES,
    PRODUCT,
    describe,
    every_finding,
    gate_environment,
    green_tools,
    local_report,
    named_at,
    result_of,
    secret_value,
    term,
    text_without_paths,
)

from grithstow.gates.models import GateReport, GateStatus

SENTINEL = "SENTINEL-LINE-S08-NOT-IN-REPORTS"

FACTORY_FILES: tuple[str, ...] = (
    "src/grithstow/gates/extra.py",
    "src/grithstow/__init__.py",
    "tools/gates/run_all.sh",
    "AGENTS.md",
    "ORCHESTRATOR.md",
    ".claude/agents/builder.md",
    "config/denylist.yaml",
    "backlog/tickets/S9-1.yaml",
    "ledger/spend-P1.csv",
    ".github/workflows/factory-gates.yml",
    ".github/workflows/reuse-factory.yml",
    "backlog/old.md",  # a file moved into backlog/ is added at its new path
)
PRODUCT_FILES: tuple[str, ...] = (
    "README.md",
    "src/app.py",
    ".github/workflows/own-ci.yml",
    "docs/guide.md",
)
WORKFLOWS: dict[str, str] = {
    ".github/workflows/factory-gates.yml": (
        "name: gates\non: push\njobs:\n  gates:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: bash -p tools/gates/run_all.sh .\n"
    ),
    ".github/workflows/reuse-factory.yml": (
        "name: reuse\non: push\njobs:\n  call:\n"
        "    uses: fpokrzywa/grithstow_factory/.github/workflows/ci.yml@main\n"
    ),
    ".github/workflows/own-ci.yml": (
        "name: ci\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: pytest\n"
    ),
}


def init_repo(tmp_path_factory: pytest.TempPathFactory, name: str) -> Repo:
    path = tmp_path_factory.mktemp(name)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    return Repo(path)


def boundary_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for name in (*FACTORY_FILES, *PRODUCT_FILES):
        if name == "backlog/old.md":
            continue
        files[name] = WORKFLOWS.get(name, f"{SENTINEL}\nline two\n")
    return files


@pytest.fixture(scope="module")
def boundary_tree(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    repo = init_repo(tmp_path_factory, "boundary")
    commit_green_project(repo)
    commit_files(repo, {"docs/old.md": f"{SENTINEL}\nmoved\n"})
    base = repo.head()
    (repo.path / "backlog").mkdir()
    git(repo.path, "mv", "docs/old.md", "backlog/old.md")
    commit_files(repo, boundary_files())
    return repo.path, base


@pytest.fixture(scope="module")
def product_report(boundary_tree: tuple[Path, str]) -> GateReport:
    path, base = boundary_tree
    return local_report(path, base, project=PRODUCT, only=["boundary"])


@pytest.mark.parametrize("name", FACTORY_FILES)
def test_a_factory_file_in_a_product_diff_is_refused_naming_the_path(
    product_report: GateReport, name: str
) -> None:
    boundary = result_of(product_report, "boundary")
    assert boundary.status is GateStatus.FAIL, describe(product_report)
    hits = [
        found
        for found in named_at(boundary.findings, name, None)
        if found.rule.startswith("boundary.")
    ]
    assert hits, f"{name} is not named: {describe(product_report)}"


@pytest.mark.parametrize("name", PRODUCT_FILES)
def test_a_product_file_in_the_same_diff_is_not_refused(
    product_report: GateReport, name: str
) -> None:
    assert not named_at(result_of(product_report, "boundary").findings, name, None)


def test_a_refusal_never_repeats_file_content(product_report: GateReport) -> None:
    assert SENTINEL not in text_without_paths(product_report)


def test_the_gate_blocks_the_report_and_names_its_rule(
    product_report: GateReport,
) -> None:
    assert not product_report.passed
    lines = [item for item in product_report.blocked_reasons if "boundary" in item]
    assert lines, product_report.blocked_reasons
    assert "boundary." in lines[0]


def test_the_boundary_is_not_applicable_for_the_factory_with_a_reason(
    boundary_tree: tuple[Path, str],
) -> None:
    path, base = boundary_tree
    report = local_report(path, base, project=FACTORY_PROJECT, only=["boundary"])

    boundary = result_of(report, "boundary")
    assert boundary.status is GateStatus.NOT_APPLICABLE, describe(report)
    assert boundary.is_green
    assert boundary.findings == ()
    assert boundary.detail.strip(), "not_applicable must say why"


def test_a_clean_product_diff_passes_every_local_gate_and_has_the_local_set(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    repo = init_repo(tmp_path_factory, "boundary-clean")
    commit_green_project(repo)
    base = repo.head()
    git(repo.path, "checkout", "-q", "-b", "story/S0-8")
    commit_files(repo, {"src/feature.py": "VALUE = 2\n"}, "S0-8: add the feature")
    tools = green_tools(
        tmp_path_factory.mktemp("clean-tools"), ["src/app.py", "src/feature.py"]
    )
    with gate_environment(tools):
        report = local_report(repo.path, base)

    assert {item.gate for item in report.results} == LOCAL_GATES, describe(report)
    assert report.stage == "local"
    assert report.passed is True, describe(report)
    assert report.blocked_reasons == ()
    assert result_of(report, "boundary").status is GateStatus.PASS


# --- commit messages, branch names and file names ---------------------------------------


def scan_report(
    tmp_path_factory: pytest.TempPathFactory,
    name: str,
    *,
    message: str = "S0-8: change",
    branch: str = "story/S0-8",
    files: Mapping[str, str] | None = None,
) -> GateReport:
    repo = init_repo(tmp_path_factory, name)
    commit_green_project(repo)
    base = repo.head()
    git(repo.path, "checkout", "-q", "-b", branch)
    commit_files(repo, files or {"src/feature.py": "VALUE = 2\n"}, message)
    with gate_environment():
        return local_report(
            repo.path,
            base,
            only=["secrets", "forbidden_source", "boundary"],
        )


def red_gates(report: GateReport) -> list[str]:
    return [item.gate for item in report.results if not item.is_green]


def scan_rules(report: GateReport) -> list[str]:
    return [found.rule for _, found in every_finding(report)]


def test_control_a_normal_message_branch_and_file_name_pass_the_scan(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    report = scan_report(tmp_path_factory, "scan-clean")
    assert red_gates(report) == [], describe(report)


def test_a_commit_message_with_a_denylisted_term_is_a_finding_never_printed(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    report = scan_report(
        tmp_path_factory, "scan-message-term", message=f"S0-8: notes about {term()}"
    )
    assert "forbidden_source" in red_gates(report), describe(report)
    assert "forbidden_source.commit" in scan_rules(report), describe(report)
    assert term() not in text_without_paths(report)
    assert all(term() not in (found.path or "") for _, found in every_finding(report))


def test_a_branch_name_with_a_denylisted_term_is_a_finding_never_printed(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    report = scan_report(
        tmp_path_factory, "scan-branch-term", branch=f"feature/{term()}-work"
    )
    assert "forbidden_source" in red_gates(report), describe(report)
    assert "forbidden_source.commit" in scan_rules(report), describe(report)
    assert term() not in text_without_paths(report)
    assert all(term() not in (found.path or "") for _, found in every_finding(report))


def test_an_added_file_name_with_a_denylisted_term_is_a_finding(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    name = f"src/{term()}_adapter.py"
    report = scan_report(tmp_path_factory, "scan-file-term", files={name: "X = 1\n"})
    assert "forbidden_source.path" in scan_rules(report), describe(report)
    assert term() not in text_without_paths(report)


def secret_in_scan(report: GateReport, value: str) -> None:
    assert red_gates(report), f"nothing is red: {describe(report)}"
    rules = scan_rules(report)
    assert any(
        rule.startswith(("secret.", "boundary.")) or rule == "forbidden_source.commit"
        for rule in rules
    ), describe(report)
    every_text = text_without_paths(report) + "\n".join(
        found.path or "" for _, found in every_finding(report)
    )
    assert value not in every_text


def test_a_commit_message_with_a_secret_is_a_finding_never_printed(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    value = secret_value()
    report = scan_report(
        tmp_path_factory, "scan-message-secret", message=f"S0-8: token {value}"
    )
    secret_in_scan(report, value)


def test_a_branch_name_with_a_secret_is_a_finding_never_printed(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    value = secret_value()
    report = scan_report(
        tmp_path_factory, "scan-branch-secret", branch=f"feature/{value}"
    )
    secret_in_scan(report, value)


def test_an_added_file_name_with_a_secret_is_a_finding_never_printed(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    value = secret_value()
    report = scan_report(
        tmp_path_factory,
        "scan-file-secret",
        files={f"src/{value}.txt": "plain text\n"},
    )
    secret_in_scan(report, value)


# --- history: the boundary reads the final diff, the scans read every commit --------------


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """Four commits: each adds something bad, the next one deletes it again."""
    repo = init_repo(tmp_path_factory, "history")
    commit_green_project(repo)
    base = repo.head()
    commit_files(repo, {"AGENTS.md": "# internal rules\n"}, "S0-8: add a file")
    git(repo.path, "rm", "-q", "AGENTS.md")
    repo.commit("S0-8: remove it again")
    commit_files(repo, {f"src/{term()}_adapter.py": "X = 1\n"}, "S0-8: add a path")
    git(repo.path, "rm", "-q", f"src/{term()}_adapter.py")
    repo.commit("S0-8: remove the path")
    commit_files(repo, {"src/keep.py": "X = 1\n"}, f"S0-8: notes about {term()}")
    return repo.path, base


def test_a_factory_file_added_and_deleted_again_is_not_in_the_final_diff(
    history: tuple[Path, str],
) -> None:
    path, base = history
    report = local_report(path, base, only=["boundary"])

    boundary = result_of(report, "boundary")
    assert boundary.status is GateStatus.PASS, describe(report)
    assert not named_at(boundary.findings, "AGENTS.md", None)


def test_the_path_scan_reads_every_commit_not_only_the_final_tree(
    history: tuple[Path, str],
) -> None:
    path, base = history
    report = local_report(path, base, only=["forbidden_source"])

    rules = [found.rule for _, found in every_finding(report)]
    assert "forbidden_source.path" in rules, describe(report)


def test_the_commit_scan_reads_every_commit_message(
    history: tuple[Path, str],
) -> None:
    path, base = history
    report = local_report(path, base, only=["forbidden_source"])

    assert "forbidden_source.commit" in [
        found.rule for _, found in every_finding(report)
    ], describe(report)
    assert term() not in text_without_paths(report)


def test_a_secret_added_in_one_commit_and_deleted_in_the_next_is_still_found(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    repo = init_repo(tmp_path_factory, "history-secret")
    commit_green_project(repo)
    base = repo.head()
    value = secret_value()
    commit_files(repo, {"src/oops.py": f'TOKEN = "{value}\n"'}, "S0-8: oops")
    git(repo.path, "rm", "-q", "src/oops.py")
    repo.commit("S0-8: undo")
    with gate_environment():
        report = local_report(repo.path, base, only=["secrets"])

    assert any(
        found.rule.startswith("secret.") and found.path == "src/oops.py"
        for _, found in every_finding(report)
    ), describe(report)
    assert value not in text_without_paths(report)


def test_an_unknown_project_has_no_profile_and_the_boundary_is_an_error(
    boundary_tree: tuple[Path, str],
) -> None:
    path, base = boundary_tree
    report = local_report(path, base, project="no-such-project", only=["boundary"])

    boundary = result_of(report, "boundary")
    assert boundary.status is GateStatus.ERROR, describe(report)
    assert not boundary.is_green
