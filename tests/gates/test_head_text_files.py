"""S0-1b T6: the clean-checkout comparison normalizes line endings only for text at HEAD.

The checkout is compared with HEAD before the gates run. A CRLF file is accepted for its
LF blob because git converts line endings for text files. That conversion does not apply
to a binary file, so a binary file must match byte for byte, and whether a file is text
is decided by git's attributes at HEAD (not the ones on disk). A text file with CRLF stays
accepted: that is the control.

Every case uses the real gate: run_all.sh takes its checkout snapshot, and a difference is
a checkout.modified finding on the gate's result.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from repo_support import GateRun, Repo, gate_result, git, scrubbed_env
from s01_support import commit_files, commit_green_project

BINARY_LF = b"\x00\x01\x02\n\x03\x04\n"
BINARY_CRLF = b"\x00\x01\x02\r\n\x03\x04\r\n"
TEXT_LF = "first line\nsecond line\n"
TEXT_CRLF = "first line\r\nsecond line\r\n"
HEAD_ATTRIBUTES_BINARY = "*.dat -text\n"


def _gate_error_paths(result: GateRun) -> set[str]:
    assert result.report is not None, result.output
    found = gate_result(result.report, "licenses")
    return {
        str(item["path"])
        for item in found["findings"]
        if item["rule"] == "checkout.modified" and item["path"] is not None
    }


@pytest.mark.parametrize(
    ("case", "head_bytes", "disk_bytes"),
    [
        ("nul-bytes", BINARY_LF, BINARY_CRLF),
        ("nul-bytes-large-lines", b"\x00" + b"a\n" * 40, b"\x00" + b"a\r\n" * 40),
    ],
    ids=["nul-bytes", "nul-bytes-large-lines"],
)
def test_a_binary_file_with_changed_line_endings_is_a_finding(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    case: str,
    head_bytes: bytes,
    disk_bytes: bytes,
) -> None:
    # Hole today: CRLF is folded to LF for every file, binary or not.
    repo = new_repo(f"binary-eol-{case}")
    commit_green_project(repo)
    commit_files(repo, {"assets/blob.bin": head_bytes}, "binary at HEAD")
    (repo.path / "assets" / "blob.bin").write_bytes(disk_bytes)

    result = run_gates(repo.path, only=["licenses"])

    assert gate_result(result.report or {}, "licenses")["status"] != "pass", (
        result.output
    )
    assert "assets/blob.bin" in _gate_error_paths(result), result.output


def test_a_file_marked_binary_at_head_with_changed_line_endings_is_a_finding(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Hole today: the file is text-looking, but HEAD's .gitattributes says -text.
    repo = new_repo("marked-binary-eol")
    commit_green_project(repo)
    repo.write(".gitattributes", HEAD_ATTRIBUTES_BINARY)
    data = repo.write("data/table.dat", TEXT_LF)
    repo.commit("marked binary at HEAD")
    data.write_bytes(TEXT_CRLF.encode("utf-8"))

    result = run_gates(repo.path, only=["licenses"])

    assert gate_result(result.report or {}, "licenses")["status"] != "pass", (
        result.output
    )
    assert "data/table.dat" in _gate_error_paths(result), result.output


def test_attributes_are_read_from_head_not_from_disk(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Hole today (the CRLF is folded for every file). The disk .gitattributes is changed
    # to make the file text, which would make it text on disk: HEAD still says -text, so
    # the byte comparison applies and the CRLF file is a finding (the attributes file is
    # itself a finding, because it differs from HEAD).
    repo = new_repo("head-attributes")
    commit_green_project(repo)
    repo.write(".gitattributes", HEAD_ATTRIBUTES_BINARY)
    data = repo.write("data/table.dat", TEXT_LF)
    repo.commit("marked binary at HEAD")
    repo.write(".gitattributes", "*.dat text eol=lf\n")
    data.write_bytes(TEXT_CRLF.encode("utf-8"))

    result = run_gates(repo.path, only=["licenses"])

    assert "data/table.dat" in _gate_error_paths(result), result.output


def test_a_text_file_with_crlf_is_still_accepted(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    # Control: a text file that git treats as text at HEAD may carry CRLF on disk, as
    # git writes it on checkout with autocrlf. The gate stays green and reports nothing.
    repo = new_repo("text-crlf")
    commit_green_project(repo)
    notes = repo.write("docs/notes.txt", TEXT_LF)
    repo.commit("text at HEAD")
    notes.write_bytes(TEXT_CRLF.encode("utf-8"))

    result = run_gates(repo.path, only=["licenses"])

    assert "docs/notes.txt" not in _gate_error_paths(result), result.output
    assert gate_result(result.report or {}, "licenses")["status"] == "pass", (
        result.output
    )


# --- S0-1b U6 and U7: "text" is what git says, read from HEAD, and nothing else decides ---
# A CRLF-only change passes exactly when git calls the file text at HEAD. The expected
# answer is asked of real git: a clone of HEAD (attributes come from HEAD, and the clone
# has no .git/info/attributes), with the global attributes file pointed at an empty file.
#   text set (text, text eol=crlf, text=auto on text)  -> text
#   text unset (-text, binary)                         -> binary
#   unspecified or auto: git's own rule, a NUL in the blob -> binary, otherwise text
TEXT = TEXT_LF.encode("utf-8")
TEXT_CRLF_BYTES = TEXT_CRLF.encode("utf-8")
NO_GLOBAL_ATTRIBUTES = "no-global-attributes"


def head_clone(repo: Repo, tmp_path: Path) -> Path:
    clone = tmp_path / "head-clone"
    git(tmp_path, "clone", "-q", str(repo.path), str(clone))
    (tmp_path / NO_GLOBAL_ATTRIBUTES).write_bytes(b"")
    return clone


def git_calls_text(clone: Path, tmp_path: Path, rel: str, head: bytes) -> bool:
    empty = (tmp_path / NO_GLOBAL_ATTRIBUTES).as_posix()
    proc = subprocess.run(
        [
            "git",
            "-c",
            f"core.attributesFile={empty}",
            "check-attr",
            "text",
            "--",
            rel,
        ],
        cwd=clone,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=scrubbed_env(),
        timeout=120,
        check=True,
    )
    value = proc.stdout.strip().rsplit(": ", 1)[-1]
    if value == "set":
        return True
    if value == "unset":
        return False
    return b"\0" not in head[:8000]


def crlf_only_change_is_flagged(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    name: str,
    committed: dict[str, bytes],
    changed: Sequence[str],
    extra_env: dict[str, str] | None = None,
) -> GateRun:
    """Commit `committed`, change each `changed` file to CRLF only, and check each one."""
    repo = new_repo(name)
    commit_green_project(repo)
    commit_files(repo, committed, "case at HEAD")
    clone = head_clone(repo, tmp_path)
    text = {
        rel: git_calls_text(clone, tmp_path, rel, committed[rel]) for rel in changed
    }
    for rel in changed:
        (repo.path / rel).write_bytes(committed[rel].replace(b"\n", b"\r\n"))

    result = run_gates(repo.path, only=["licenses"], extra_env=extra_env)

    flagged = _gate_error_paths(result)
    for rel in changed:
        assert (rel in flagged) == (not text[rel]), (
            f"{rel}: git calls it text={text[rel]}, flagged={rel in flagged}\n"
            f"{result.output}"
        )
    return result


ATTRIBUTE_CASES: tuple[tuple[str, dict[str, bytes], tuple[str, ...]], ...] = (
    (
        "negated-class-versus-slash",
        {
            ".gitattributes": b"*.dat -text\ndir/x[!z]y.dat text\n",
            "dir/x/y.dat": TEXT,
            "dir/xqy.dat": TEXT,
        },
        ("dir/x/y.dat", "dir/xqy.dat"),
    ),
    (
        "leading-slash",
        {
            ".gitattributes": b"/root.dat -text\n",
            "root.dat": TEXT,
            "sub/root.dat": TEXT,
        },
        ("root.dat", "sub/root.dat"),
    ),
    (
        "trailing-slash",
        {".gitattributes": b"vendor/ -text\n", "vendor/a.txt": TEXT},
        ("vendor/a.txt",),
    ),
    (
        "double-star",
        {
            ".gitattributes": b"**/gen.dat -text\n",
            "gen.dat": TEXT,
            "a/b/gen.dat": TEXT,
        },
        ("gen.dat", "a/b/gen.dat"),
    ),
    (
        "nested-override",
        {
            ".gitattributes": b"*.dat -text\n",
            "sub/.gitattributes": b"*.dat text\n",
            "top.dat": TEXT,
            "sub/y.dat": TEXT,
        },
        ("top.dat", "sub/y.dat"),
    ),
    (
        "unrelated-macro-with-eol-crlf-file",
        {
            ".gitattributes": b"[attr]notes -text\n*.txt text eol=crlf\n",
            "docs/win.txt": TEXT,
        },
        ("docs/win.txt",),
    ),
    (
        "text-eol-crlf",
        {".gitattributes": b"*.txt text eol=crlf\n", "docs/win.txt": TEXT},
        ("docs/win.txt",),
    ),
    (
        "minus-text",
        {".gitattributes": b"*.dat -text\n", "data/t.dat": TEXT},
        ("data/t.dat",),
    ),
    (
        "binary-macro",
        {".gitattributes": b"*.bin binary\n", "assets/a.bin": TEXT},
        ("assets/a.bin",),
    ),
    (
        "text-auto-text-content",
        {".gitattributes": b"* text=auto\n", "notes.md": TEXT},
        ("notes.md",),
    ),
    (
        "text-auto-nul-content",
        {".gitattributes": b"* text=auto\n", "assets/blob.dat": BINARY_LF},
        ("assets/blob.dat",),
    ),
    (
        "case-of-the-pattern",
        {".gitattributes": b"*.DAT -text\n", "data/x.dat": TEXT},
        ("data/x.dat",),
    ),
)


@pytest.mark.parametrize(
    ("case", "committed", "changed"),
    ATTRIBUTE_CASES,
    ids=[case for case, _, _ in ATTRIBUTE_CASES],
)
def test_a_crlf_only_change_follows_what_git_calls_text(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    case: str,
    committed: dict[str, bytes],
    changed: tuple[str, ...],
) -> None:
    # Hole today: the hand-written attribute parser is wrong for several of these, and any
    # attribute macro turns text handling off for the whole tree.
    crlf_only_change_is_flagged(
        new_repo, run_gates, tmp_path, f"attr-{case}", committed, changed
    )


def test_the_info_attributes_file_has_no_effect(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # .git/info/attributes says -text here; the gate reads HEAD's attributes only, so the
    # CRLF-only file stays text (git's answer in the clone, which has no info file).
    repo = new_repo("info-attributes")
    commit_green_project(repo)
    commit_files(repo, {"data/table.dat": TEXT}, "text at HEAD")
    clone = head_clone(repo, tmp_path)
    assert git_calls_text(clone, tmp_path, "data/table.dat", TEXT)
    info = repo.path / ".git" / "info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "attributes").write_bytes(b"*.dat -text\n")
    (repo.path / "data" / "table.dat").write_bytes(TEXT_CRLF_BYTES)

    result = run_gates(repo.path, only=["licenses"])

    assert "data/table.dat" not in _gate_error_paths(result), result.output


def test_a_global_attributes_file_has_no_effect(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # A global attributes file (XDG and HOME pointed at it) says -text; the gate ignores it.
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".config" / "git" / "attributes").write_bytes(b"*.dat -text\n")
    repo = new_repo("global-attributes")
    commit_green_project(repo)
    commit_files(repo, {"data/table.dat": TEXT}, "text at HEAD")
    clone = head_clone(repo, tmp_path)
    assert git_calls_text(clone, tmp_path, "data/table.dat", TEXT)
    (repo.path / "data" / "table.dat").write_bytes(TEXT_CRLF_BYTES)

    result = run_gates(
        repo.path,
        only=["licenses"],
        extra_env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")},
    )

    assert "data/table.dat" not in _gate_error_paths(result), result.output


# --- S0-1b V4 and V5: real git is the oracle for "clean", "modified" and "text" -------------
# Each scenario lives in its own folder of one repository (its own .gitattributes, files
# beside it), so one gate run covers all of them and a mismatch names the scenario.
#   clean:    a checkout written by git itself (git clone, whatever core.autocrlf says) is
#             clean for git, so the gate must accept it, CRLF files included.
#   modified: after a line-ending flip (LF to CRLF, or CRLF to LF) or a content change,
#             the gate reports exactly the files `git diff` calls changed. For the flip
#             git is asked with core.autocrlf=true, which is how a Windows host sees a
#             file with no attribute: text by content. Git's attribute precedence (macros,
#             nested files, -binary, text=auto with eol) and core.ignoreCase decide.
# The oracle runs git with an empty global attributes file and no system attributes.
SCENARIO_BYTES = b"one\ntwo\nthree\n"
LONE_CR_BYTES = b"one\rtwo\nthree\n"
GIT_SCENARIOS: dict[str, dict[str, bytes]] = {
    "binary-then-text-auto-eol-crlf": {
        ".gitattributes": b"*.dat binary\n*.dat text=auto eol=crlf\n",
        "a.dat": SCENARIO_BYTES,
    },
    "text-then-binary": {
        ".gitattributes": b"*.dat text\n*.dat binary\n",
        "a.dat": SCENARIO_BYTES,
    },
    "nested-text-auto-eol-crlf-over-binary": {
        ".gitattributes": b"*.dat binary\n",
        "sub/.gitattributes": b"*.dat text=auto eol=crlf\n",
        "sub/a.dat": SCENARIO_BYTES,
        "top.dat": SCENARIO_BYTES,
    },
    "nested-binary-over-text-eol-crlf": {
        ".gitattributes": b"*.dat text eol=crlf\n",
        "sub/.gitattributes": b"*.dat binary\n",
        "sub/a.dat": SCENARIO_BYTES,
        "top.dat": SCENARIO_BYTES,
    },
    "minus-binary": {
        ".gitattributes": b"*.dat binary\n*.dat -binary\n",
        "a.dat": SCENARIO_BYTES,
        "b.dat": BINARY_LF,
    },
    "minus-binary-then-text-auto-eol-crlf": {
        ".gitattributes": b"*.dat binary\n*.dat -binary\n*.dat text=auto eol=crlf\n",
        "a.dat": SCENARIO_BYTES,
        "b.dat": BINARY_LF,
    },
    "text-auto-eol-lf": {
        ".gitattributes": b"*.dat text=auto eol=lf\n",
        "a.dat": SCENARIO_BYTES,
        "b.dat": BINARY_LF,
    },
    "text-auto-eol-crlf": {
        ".gitattributes": b"*.dat text=auto eol=crlf\n",
        "a.dat": SCENARIO_BYTES,
        "b.dat": BINARY_LF,
    },
    "text-auto-lone-cr": {
        ".gitattributes": b"*.dat text=auto\n",
        "a.dat": LONE_CR_BYTES,
    },
    "binary-macro-then-text-eol-lf": {
        ".gitattributes": b"*.dat binary\n*.dat text eol=lf\n",
        "a.dat": SCENARIO_BYTES,
    },
    "minus-text-then-text": {
        ".gitattributes": b"*.dat -text\n*.dat text\n",
        "a.dat": SCENARIO_BYTES,
    },
    "minus-text-with-eol-crlf": {
        ".gitattributes": b"*.dat -text eol=crlf\n",
        "a.dat": SCENARIO_BYTES,
    },
    "text-set-on-nul-content": {
        ".gitattributes": b"*.dat text\n",
        "a.dat": BINARY_LF,
    },
    "eol-crlf-without-text": {
        ".gitattributes": b"*.dat eol=crlf\n",
        "a.dat": SCENARIO_BYTES,
    },
    "no-attributes": {"a.dat": SCENARIO_BYTES, "b.dat": BINARY_LF},
}


def attributes_free_env() -> dict[str, str]:
    return scrubbed_env({"GIT_ATTR_NOSYSTEM": "1"})


def run_plain_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=attributes_free_env(),
        timeout=300,
        check=True,
    )
    return proc.stdout


def commit_scenarios(
    repo: Repo, scenarios: dict[str, dict[str, bytes]]
) -> dict[str, bytes]:
    """The green project plus every scenario under `<name>/`; its tracked file bytes."""
    commit_green_project(repo)
    files = {
        f"{name}/{rel}": data
        for name, entries in scenarios.items()
        for rel, data in entries.items()
    }
    commit_files(repo, files, "scenarios")
    return files


def clone_by_git(source: Repo, tmp_path: Path, name: str, autocrlf: str) -> Path:
    """What `git clone` leaves on disk, with attributes read from the index at checkout."""
    empty = tmp_path / NO_GLOBAL_ATTRIBUTES
    empty.write_bytes(b"")
    checkout = tmp_path / name
    run_plain_git(
        tmp_path,
        "clone",
        "-q",
        "-c",
        f"core.autocrlf={autocrlf}",
        "-c",
        "core.safecrlf=false",
        "-c",
        f"core.attributesFile={empty.as_posix()}",
        str(source.path),
        str(checkout),
    )
    return checkout


def git_modified(checkout: Path, tmp_path: Path, autocrlf: str) -> set[str]:
    """Tracked files whose content `git diff` calls changed, with core.autocrlf as given.

    `git diff` compares the converted content (what `git add` would store), as a person
    sees a file after a line-ending change. `git status` and `ls-files -m` call a file
    modified as soon as its size differs from the one in the index, which is a stat
    shortcut and no statement about content.
    """
    empty = (tmp_path / NO_GLOBAL_ATTRIBUTES).as_posix()
    raw = run_plain_git(
        checkout,
        "-c",
        f"core.autocrlf={autocrlf}",
        "-c",
        "core.safecrlf=false",
        "-c",
        f"core.attributesFile={empty}",
        "diff",
        "--name-only",
        "-z",
        "--no-ext-diff",
        "--no-textconv",
    )
    return {entry for entry in raw.split("\0") if entry}


def flip_line_endings(data: bytes) -> bytes:
    """CRLF to LF where the file has CRLF, else LF to CRLF."""
    if b"\r\n" in data:
        return data.replace(b"\r\n", b"\n")
    return data.replace(b"\n", b"\r\n")


def flagged_paths(result: GateRun) -> set[str]:
    return _gate_error_paths(result)


def assert_gate_agrees_with_git(
    result: GateRun, tracked: Sequence[str], modified: set[str]
) -> None:
    """The gate flags exactly the tracked files git calls changed."""
    flagged = flagged_paths(result) & set(tracked)
    assert flagged == modified, (
        f"gate flagged but git calls clean: {sorted(flagged - modified)}; "
        f"git calls modified but the gate accepts: {sorted(modified - flagged)}\n"
        f"{result.output}"
    )


@pytest.mark.parametrize("autocrlf", ["false", "true"])
def test_a_checkout_written_by_git_is_accepted(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    autocrlf: str,
) -> None:
    # Hole today for the precedence cases: a `binary` macro that git has already
    # overridden is applied a second time, so a file git checked out with CRLF is
    # compared byte for byte with its LF blob.
    source = new_repo(f"git-clean-source-{autocrlf}")
    commit_scenarios(source, GIT_SCENARIOS)
    checkout = clone_by_git(source, tmp_path, f"git-clean-{autocrlf}", autocrlf)
    assert git_modified(checkout, tmp_path, autocrlf) == set(), "the oracle itself"

    result = run_gates(checkout, only=["licenses"])

    assert flagged_paths(result) == set(), result.output
    assert gate_result(result.report or {}, "licenses")["status"] == "pass", (
        result.output
    )


def test_binary_then_text_auto_eol_crlf_checkout_is_accepted(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # The reviewer's case alone: a binary rule, then text=auto eol=crlf for the same
    # path. git checks an ASCII file out with CRLF; that is a clean checkout.
    scenario = {"x": GIT_SCENARIOS["binary-then-text-auto-eol-crlf"]}
    source = new_repo("git-reviewer-source")
    commit_scenarios(source, scenario)
    checkout = clone_by_git(source, tmp_path, "git-reviewer", "false")
    assert (checkout / "x" / "a.dat").read_bytes() == SCENARIO_BYTES.replace(
        b"\n", b"\r\n"
    ), "git writes CRLF here"

    result = run_gates(checkout, only=["licenses"])

    assert flagged_paths(result) == set(), result.output


def test_a_line_ending_flip_is_flagged_exactly_when_git_calls_the_file_modified(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # Hole today for the precedence cases, in both directions: the gate accepts or
    # rejects some flips that git does not.
    source = new_repo("git-flip-source")
    files = commit_scenarios(source, GIT_SCENARIOS)
    checkout = clone_by_git(source, tmp_path, "git-flip", "false")
    tracked = [rel for rel in files if not rel.endswith(".gitattributes")]
    for rel in tracked:
        target = checkout / rel
        target.write_bytes(flip_line_endings(target.read_bytes()))
    modified = git_modified(checkout, tmp_path, "true")
    assert modified, "the oracle must call some flip modified"
    assert modified != set(tracked), "and must accept some flips"

    result = run_gates(checkout, only=["licenses"])

    assert_gate_agrees_with_git(result, tracked, modified)


def test_a_content_change_is_flagged_in_every_scenario(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    # Control: a changed byte is a modified file for git and for the gate, text or not.
    source = new_repo("git-content-source")
    files = commit_scenarios(source, GIT_SCENARIOS)
    checkout = clone_by_git(source, tmp_path, "git-content", "false")
    tracked = [rel for rel in files if not rel.endswith(".gitattributes")]
    for rel in tracked:
        target = checkout / rel
        target.write_bytes(target.read_bytes() + b"x")
    modified = git_modified(checkout, tmp_path, "true")
    assert modified == set(tracked), "the oracle itself"

    result = run_gates(checkout, only=["licenses"])

    assert_gate_agrees_with_git(result, tracked, modified)


# core.ignoreCase of the source repository decides how its attributes match names. It is
# set in the repository under test, whatever the platform's default is.
IGNORE_CASE_SCENARIOS: dict[str, dict[str, bytes]] = {
    "upper-pattern-lower-file": {
        ".gitattributes": b"*.DAT -text\n",
        "x.dat": SCENARIO_BYTES,
    },
    "lower-pattern-upper-file": {
        ".gitattributes": b"*.dat -text\n",
        "X.DAT": SCENARIO_BYTES,
    },
    "mixed-case-file-name": {
        ".gitattributes": b"Notes.TXT -text\n",
        "notes.txt": SCENARIO_BYTES,
    },
    "directory-case": {
        ".gitattributes": b"Vendor/*.bin -text\n",
        "vendor/x.bin": SCENARIO_BYTES,
    },
    "same-case": {".gitattributes": b"*.dat -text\n", "x.dat": SCENARIO_BYTES},
}
CASE_BLIND = (
    "upper-pattern-lower-file",
    "lower-pattern-upper-file",
    "mixed-case-file-name",
    "directory-case",
)


@pytest.mark.parametrize("ignore_case", ["true", "false"])
def test_attributes_match_names_the_way_the_source_repository_does(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    ignore_case: str,
) -> None:
    # Hole today on every platform for one of the two settings: the gate matches with
    # the case rule of its own scratch repository (the platform's default), not the one
    # of the repository under test.
    repo = new_repo(f"ignore-case-{ignore_case}")
    git(repo.path, "config", "core.ignoreCase", ignore_case)
    files = commit_scenarios(repo, IGNORE_CASE_SCENARIOS)
    tracked = [rel for rel in files if not rel.endswith(".gitattributes")]
    for rel in tracked:
        (repo.path / rel).write_bytes(flip_line_endings(files[rel]))
    empty = tmp_path / NO_GLOBAL_ATTRIBUTES
    empty.write_bytes(b"")
    modified = git_modified(repo.path, tmp_path, "true")
    blind = {
        f"{name}/{rel}"
        for name in CASE_BLIND
        for rel in IGNORE_CASE_SCENARIOS[name]
        if rel != ".gitattributes"
    }
    expected = {rel for rel in tracked if rel not in blind or ignore_case == "true"}
    assert modified == expected, "the oracle itself"

    result = run_gates(repo.path, only=["licenses"])

    assert_gate_agrees_with_git(result, tracked, expected)
