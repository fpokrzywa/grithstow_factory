"""S0-1 R12: in a product repo with --base, content findings cover only added lines.

docs/contracts/forbidden-source-scan.md: text of a product repo is scanned for the
lines added in base..HEAD; an unchanged historical line must not block an unrelated
story. Paths and dependencies of changed files are scanned as before. The factory repo
(the running factory's own folder, or --project fpokrzywa/grithstow_factory) is always
scanned whole, and without --base nothing is limited.
"""

from __future__ import annotations

import codecs
import sys
from collections.abc import Callable
from pathlib import Path

from repo_support import (
    FORBIDDEN_TERMS,
    GateRun,
    Repo,
    gate_findings,
    gate_result,
    git,
    read_json_object,
    run_bash,
    scrubbed_env,
)
from s01_support import commit_files, copy_factory, run_gate_cli

TERM = FORBIDDEN_TERMS[0]
OLD = f"import {TERM}\n"
PRODUCT = "fpokrzywa/linnake"
FACTORY = "fpokrzywa/grithstow_factory"

Found = list[tuple[str, str | None, int | None]]


def scan(
    repo: Repo,
    tmp_path: Path,
    base: str | None,
    *,
    project: str | None = PRODUCT,
) -> tuple[GateRun, Found]:
    args = ["--only", "forbidden_source"]
    if base is not None:
        args += ["--base", base]
    if project is not None:
        args += ["--project", project]
    result = run_gate_cli(repo.path, tmp_path / "report.json", tmp_path / "state", args)
    assert result.report is not None, result.output
    found: Found = [
        (item["rule"], item["path"], item["line"])
        for item in gate_findings(result.report, "forbidden_source")
    ]
    return result, found


def test_an_old_line_in_an_unchanged_file_does_not_block_a_new_clean_file(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-old-unchanged")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"new.py": "b = 2\n"}, "unrelated story")

    result, found = scan(repo, tmp_path, base)

    assert found == [], found
    assert result.returncode == 0, result.output


def test_an_old_line_in_a_file_that_gains_a_clean_line_does_not_block(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-old-same-file")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"legacy.py": f"a = 1\n{OLD}b = 2\n"}, "append")

    _, found = scan(repo, tmp_path, base)

    assert found == [], found


def test_an_empty_range_scans_no_content(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-empty-range")
    commit_files(repo, {"legacy.py": OLD}, "base")

    _, found = scan(repo, tmp_path, "HEAD")

    assert found == [], found


def test_a_term_line_added_to_an_existing_file_is_reported_at_its_line(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-line")
    base = commit_files(repo, {"legacy.py": "a = 1\nb = 2\n"}, "base")
    commit_files(repo, {"legacy.py": f"a = 1\nb = 2\n{OLD}"}, "add")

    result, found = scan(repo, tmp_path, base)

    assert found == [("forbidden_source.word", "legacy.py", 3)], found
    assert result.returncode == 1, result.output


def test_a_term_in_a_new_file_of_a_later_commit_in_the_range_is_reported(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-file")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"new.py": "b = 2\n"}, "first")
    commit_files(repo, {"other.py": f"c = 3\n{OLD}"}, "second")

    _, found = scan(repo, tmp_path, base)

    assert found == [("forbidden_source.word", "other.py", 2)], found


def test_a_changed_term_line_counts_as_added(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-changed-line")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"legacy.py": f"a = 1\nimport {TERM}.sub\n"}, "change")

    _, found = scan(repo, tmp_path, base)

    assert found == [("forbidden_source.word", "legacy.py", 2)], found


def test_a_removed_term_line_passes(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-removed-line")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"legacy.py": "a = 1\n"}, "remove")

    _, found = scan(repo, tmp_path, base)

    assert found == [], found


def test_a_term_in_the_path_of_a_changed_file_is_reported(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-path")
    base = commit_files(repo, {"keep.py": "a = 1\n"}, "base")
    git(repo.path, "mv", "keep.py", f"{TERM}_helpers.py")
    repo.commit("rename")

    _, found = scan(repo, tmp_path, base)

    assert ("forbidden_source.path", f"{TERM}_helpers.py", None) in found, found


def test_a_dependency_added_in_the_range_is_reported_and_an_old_one_is_not(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-dependency")
    base = commit_files(
        repo,
        {
            "requirements.txt": f"{TERM}==1.0\n",
            "requirements-dev.txt": "pytest==8.0\n",
        },
        "base",
    )
    commit_files(repo, {"requirements-dev.txt": f"pytest==8.0\n{TERM}==1.0\n"}, "add")

    _, found = scan(repo, tmp_path, base)

    rules = {(rule, path, line) for rule, path, line in found}
    assert ("forbidden_source.dependency", "requirements-dev.txt", 2) in rules, found
    assert all(path != "requirements.txt" for _, path, _ in found), found


def test_an_unchanged_manifest_with_an_old_dependency_does_not_block(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-old-dependency")
    base = commit_files(repo, {"requirements.txt": f"{TERM}==1.0\n"}, "base")
    commit_files(repo, {"new.py": "b = 2\n"}, "unrelated story")

    _, found = scan(repo, tmp_path, base)

    assert found == [], found


def test_utf16_files_are_compared_by_their_decoded_lines(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    def wide(*lines: str) -> bytes:
        return codecs.BOM_UTF16_LE + "".join(f"{x}\n" for x in lines).encode(
            "utf-16-le"
        )

    repo = new_repo("added-utf16")
    base = commit_files(repo, {"legacy.txt": wide("a = 1", OLD.strip())}, "base")
    commit_files(repo, {"legacy.txt": wide("a = 1", OLD.strip(), "b = 2")}, "append")
    clean_head = repo.head()

    _, clean = scan(repo, tmp_path, base)
    commit_files(
        repo, {"legacy.txt": wide("a = 1", OLD.strip(), "b = 2", OLD.strip() + ".x")}
    )
    _, dirty = scan(repo, tmp_path, clean_head)

    assert clean == [], clean
    assert dirty == [("forbidden_source.word", "legacy.txt", 4)], dirty


def test_the_factory_repo_is_always_scanned_whole(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = new_repo("added-factory")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"new.py": "b = 2\n"}, "unrelated story")

    result, found = scan(repo, tmp_path, base, project=FACTORY)

    assert ("forbidden_source.word", "legacy.py", 2) in found, found
    assert result.returncode == 1, result.output


def test_a_committed_copy_of_the_factory_is_scanned_whole_with_a_base(
    tmp_path: Path,
) -> None:
    copy = copy_factory(tmp_path / "factory")
    (copy / "legacy.py").write_bytes(f"a = 1\n{OLD}".encode())
    git(copy, "add", "-f", "-A")
    git(copy, "commit", "-q", "-m", "old line")
    base = git(copy, "rev-parse", "HEAD").stdout.strip()
    (copy / "new.py").write_bytes(b"b = 2\n")
    git(copy, "add", "-f", "-A")
    git(copy, "commit", "-q", "-m", "unrelated story")
    out = tmp_path / "report.json"
    env = scrubbed_env(
        {"GRITHSTOW_STATE": str(tmp_path / "state"), "GRITHSTOW_PYTHON": sys.executable}
    )

    run_bash(
        copy / "tools" / "gates" / "run_all.sh",
        [str(copy), "--out", str(out), "--only", "forbidden_source", "--base", base],
        env=env,
        cwd=copy,
    )

    report = read_json_object(out)
    assert report is not None
    found = [
        (item["rule"], item["path"], item["line"])
        for item in gate_findings(report, "forbidden_source")
    ]
    assert found == [("forbidden_source.word", "legacy.py", 2)], found


def test_without_a_base_a_product_tree_is_scanned_whole(
    new_repo: Callable[[str], Repo], run_gates: Callable[..., GateRun]
) -> None:
    # Control: the limit applies only when a base is given.
    repo = new_repo("added-no-base")
    commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "only commit")

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "forbidden_source")["status"] == "fail"
    hits = [
        (item["path"], item["line"])
        for item in gate_findings(result.report, "forbidden_source")
    ]
    assert hits == [("legacy.py", 2)], hits


def test_a_product_repo_without_a_named_project_is_not_the_factory(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # Control for identity: nothing in the tree or its name makes it the factory.
    repo = new_repo("added-unnamed")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD}"}, "base")
    commit_files(repo, {"new.py": "b = 2\n"}, "unrelated story")

    _, found = scan(repo, tmp_path, base, project=None)

    assert found == [], found
