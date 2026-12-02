"""S0-1b V6: a checkout's attributes need HEAD's tree only, never its whole history.

The gates read HEAD straight from the checkout; only the history gates (secrets, tests)
need a copy of the history. A run that needs no history must therefore work on every
kind of checkout git itself supports:

  - a shallow clone (git clone --depth 1 from a file URL),
  - a SHA-256 repository (the checkout's object format is not the default one),
  - a repository whose objects live in another one (alternates, absolute or relative),
  - a partial clone with its older blobs missing and an origin that cannot be reached.

Expected outcomes are those of commit 2a1da7b, found by running that commit on these
very fixtures in a temporary clone:

  alternates (absolute or relative):   every gate passes, history gates included
  shallow clone:                       lint, types, licenses, forbidden_source pass;
                                       secrets and tests are ERROR (history incomplete)
  SHA-256 repository:                  lint, types, licenses, forbidden_source pass;
                                       secrets and tests are ERROR
  partial clone (blobs missing):       lint, types, licenses, forbidden_source pass;
                                       secrets and tests are ERROR

Nothing may reach the network or fetch from an origin: every clone gets a stand-in
upload-pack that records its call (and fails), and its record must stay empty. The tools
are fakes (see s01_support), so only the checkout handling is under test.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest
from repo_support import (
    REPO_ROOT,
    GateRun,
    Repo,
    gate_findings,
    gate_result,
    git,
    scrubbed_env,
)
from s01_support import (
    FakeTools,
    commit_files,
    commit_green_project,
    make_fake_tools,
    run_gate_cli,
    set_green_specs,
)

from grithstow.gates.checkout import Git, Snapshot, take_snapshot
from grithstow.gates.environment import Host
from grithstow.gates.models import GateError

NO_HISTORY_NEEDED = ("lint", "types", "licenses", "forbidden_source")
HISTORY_GATES = ("secrets", "tests")
KINDS = ("shallow", "sha256", "alternates", "alternates-relative", "partial")


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    tools = make_fake_tools(tmp_path)
    set_green_specs(tools)
    return tools


def build_source(path: Path, object_format: str | None = None) -> Repo:
    """A repository with two commits, so that a depth-1 clone really is shallow."""
    path.mkdir(parents=True)
    options = [f"--object-format={object_format}"] if object_format else []
    git(path, "init", "-q", "-b", "main", *options)
    git(path, "config", "core.autocrlf", "false")
    git(path, "config", "uploadpack.allowFilter", "true")
    git(path, "config", "uploadpack.allowAnySHA1InWant", "true")
    repo = Repo(path)
    commit_green_project(repo)
    repo.write("src/app.py", "VALUE = 2\n")
    repo.commit("second commit")
    return repo


def install_fake_upload_pack(clone: Path, tmp_path: Path) -> Path:
    """Make the clone's origin a stand-in that records every call; return its record."""
    record = tmp_path / f"{clone.name}-upload-pack.log"
    script = tmp_path / f"{clone.name}-fake-upload-pack"
    script.write_bytes(
        f"#!/bin/sh\necho called >> '{record.as_posix()}'\nexit 1\n".encode()
    )
    os.chmod(script, 0o755)
    git(clone, "config", "remote.origin.uploadpack", script.as_posix())
    git(clone, "fetch", "origin", check=False)
    assert record.is_file(), "the stand-in upload-pack is not what a fetch reaches"
    record.unlink()
    return record


def make_checkout(kind: str, tmp_path: Path) -> tuple[Path, Path | None]:
    """The checkout of one kind, and the record of its stand-in origin (clones only)."""
    source = build_source(tmp_path / "source", "sha256" if kind == "sha256" else None)
    if kind == "sha256":
        assert git(source.path, "rev-parse", "--show-object-format").stdout.strip() == (
            "sha256"
        )
        return source.path, None
    checkout = tmp_path / "checkout"
    if kind == "shallow":
        git(
            tmp_path, "clone", "-q", "--depth", "1", source.path.as_uri(), str(checkout)
        )
        shallow = git(checkout, "rev-parse", "--is-shallow-repository")
        assert shallow.stdout.strip() == "true"
    elif kind == "partial":
        git(
            tmp_path,
            "clone",
            "-q",
            "--filter=blob:none",
            source.path.as_uri(),
            str(checkout),
        )
        assert git(checkout, "config", "remote.origin.promisor").stdout.strip() == (
            "true"
        )
    else:
        git(tmp_path, "clone", "-q", "--shared", str(source.path), str(checkout))
        alternates = checkout / ".git" / "objects" / "info" / "alternates"
        assert alternates.is_file()
        if kind == "alternates-relative":
            objects = checkout / ".git" / "objects"
            relative = os.path.relpath(source.path / ".git" / "objects", objects)
            alternates.write_bytes((relative.replace("\\", "/") + "\n").encode())
            assert git(checkout, "cat-file", "-t", "HEAD").stdout.strip() == "commit"
    return checkout, install_fake_upload_pack(checkout, tmp_path)


def assert_no_origin_call(record: Path | None) -> None:
    if record is not None:
        assert not record.exists(), "a fetch from the origin was attempted"


@pytest.mark.parametrize("kind", KINDS)
def test_a_licenses_only_run_needs_no_history(
    run_gates: Callable[..., GateRun], fake_tools: FakeTools, tmp_path: Path, kind: str
) -> None:
    # Hole today for shallow, SHA-256 and partial checkouts: every snapshot first copies
    # the whole history, which a shallow boundary, another object format or missing
    # objects make impossible ("git fetch ..."). Control for the alternates.
    checkout, record = make_checkout(kind, tmp_path)

    result = run_gates(checkout, only=["licenses"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "licenses")["status"] == "pass", result.output
    assert gate_findings(result.report, "licenses") == []
    assert result.returncode == 0, result.output
    assert_no_origin_call(record)


@pytest.mark.parametrize("kind", KINDS)
def test_a_lint_only_run_needs_no_history(
    run_gates: Callable[..., GateRun], fake_tools: FakeTools, tmp_path: Path, kind: str
) -> None:
    # Same as above for the lint gate, which reads a copy of HEAD's files.
    checkout, record = make_checkout(kind, tmp_path)

    result = run_gates(checkout, only=["lint"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, "lint")["status"] == "pass", result.output
    assert result.returncode == 0, result.output
    assert_no_origin_call(record)


@pytest.mark.parametrize("kind", ["shallow", "sha256", "alternates-relative"])
def test_a_full_run_keeps_its_outcomes_on_every_kind_of_checkout(
    fake_tools: FakeTools, tmp_path: Path, kind: str
) -> None:
    # A run without --only skips nothing: the gates that need no history pass; the
    # history gates pass when the history is whole and are ERROR (never skipped, never
    # green) when it is not, so the report is not a pass.
    checkout, record = make_checkout(kind, tmp_path)

    result = run_gate_cli(
        checkout,
        tmp_path / "full-report.json",
        tmp_path / "state",
        ["--project", "fpokrzywa/linnake"],
        extra_env=fake_tools.env(),
    )

    assert result.report is not None, result.output
    names = {item["gate"] for item in result.report["results"]}
    assert names == {*NO_HISTORY_NEEDED, *HISTORY_GATES, "boundary"}, names
    boundary = gate_result(result.report, "boundary")["status"]
    # A product profile (a scratch tree has none of the factory's exempted lines).
    assert boundary == "pass", boundary
    whole = kind == "alternates-relative"
    # S0-8: of a product, forbidden_source reads every commit too.
    needs_history = {*HISTORY_GATES, "forbidden_source"}
    for name in {*NO_HISTORY_NEEDED, *HISTORY_GATES}:
        status = gate_result(result.report, name)["status"]
        expected = "pass" if whole or name not in needs_history else "error"
        assert status == expected, f"{name}: {status} {result.output}"
    assert result.report["passed"] is whole, result.output
    assert result.returncode == (0 if whole else 1), result.output
    assert_no_origin_call(record)


def test_a_shallow_checkout_still_says_its_history_is_incomplete(
    run_gates: Callable[..., GateRun], fake_tools: FakeTools, tmp_path: Path
) -> None:
    # Control: the contract's sentence for secrets and tests on a shallow checkout.
    checkout, _ = make_checkout("shallow", tmp_path)

    result = run_gates(checkout, only=["secrets", "tests"], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    for name in HISTORY_GATES:
        found = gate_result(result.report, name)
        assert found["status"] == "error", result.output
        assert "shallow" in found["detail"], found["detail"]


# --- S0-1b W4: the attributes lookup is independent of the source's object storage -------
# The gates read HEAD's .gitattributes from a scratch repository of their own. That
# repository must not add a level to the source's alternates chain: a checkout whose HEAD
# objects are N alternates deep, N the deepest plain git reads, has to be read by the
# gates too (a licenses-only and a lint-only run pass wherever git itself reads the
# checkout). The controls keep the attributes of HEAD deciding which files are text: in
# the root and in nested folders, several different files, an empty one, a macro in the
# root file, a .gitattributes that is a symbolic link entry, and a SHA-256 repository.
# The expected answer is git's own: `git check-attr --cached` on an index read from HEAD
# in a repository that shares nothing with the checkout.
def git_reads_head(path: Path) -> bool:
    """Plain git reads HEAD's tree and one of its blobs in this checkout."""
    tree = git(path, "cat-file", "-e", "HEAD^{tree}", check=False)
    blob = git(path, "cat-file", "-p", "HEAD:src/app.py", check=False)
    return (
        tree.returncode == 0 and blob.returncode == 0 and blob.stdout == "VALUE = 2\n"
    )


@pytest.fixture(scope="module")
def alternates_chain(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    """Checkouts 1, 2, ... N alternates deep, up to the deepest git reads (N)."""
    base = tmp_path_factory.mktemp("alternates-chain")
    chain = [build_source(base / "level-0").path]
    while len(chain) < 16:
        target = base / f"level-{len(chain)}"
        made = git(
            base, "clone", "-q", "--shared", str(chain[-1]), str(target), check=False
        )
        if made.returncode != 0 or not git_reads_head(target):
            break
        chain.append(target)
    return chain


def snapshot_of(checkout: Path, work: Path) -> Snapshot:
    """The gates' snapshot of a checkout, in process; GateError when it cannot be taken."""
    work.mkdir(parents=True)
    host = Host(checkout, work, REPO_ROOT)
    tool = Git(host)
    return take_snapshot(tool, checkout, tool.commit(checkout, "HEAD"), work)


def test_git_reads_a_chain_of_alternates_at_least_two_levels_deep(
    alternates_chain: list[Path],
) -> None:
    # The premise of the tests below: the deepest checkout is a real chain.
    assert len(alternates_chain) >= 3, f"{len(alternates_chain) - 1} levels"
    deepest = alternates_chain[-1]
    assert git_reads_head(deepest)
    one_more = deepest.parent / "one-more"
    again = git(
        deepest.parent,
        "clone",
        "-q",
        "--shared",
        str(deepest),
        str(one_more),
        check=False,
    )
    assert again.returncode != 0 or not git_reads_head(one_more), "N is the limit"


def test_the_snapshot_reads_a_checkout_at_every_alternates_depth_git_reads(
    alternates_chain: list[Path], tmp_path: Path
) -> None:
    # Hole today at the deepest level: the scratch repository borrows the checkout's
    # objects as one more alternate, so its chain is one longer than git reads, and
    # reading HEAD's tree from it fails. Every shallower level (and the source itself)
    # is a control.
    failed: list[str] = []
    for depth, checkout in enumerate(alternates_chain):
        try:
            snapshot = snapshot_of(checkout, tmp_path / f"work-{depth}")
        except GateError as exc:
            failed.append(f"{depth} alternates deep: {exc}")
        else:
            assert snapshot.head == git(checkout, "rev-parse", "HEAD").stdout.strip()

    assert not failed, "; ".join(failed)


@pytest.mark.parametrize("gate", ["licenses", "lint"])
def test_a_run_of_one_gate_passes_on_the_deepest_alternates_chain_git_reads(
    run_gates: Callable[..., GateRun],
    fake_tools: FakeTools,
    alternates_chain: list[Path],
    gate: str,
) -> None:
    # Hole today: the same, as the reviewer saw it: a licenses-only run is an ERROR where
    # commit 2a1da7b passed (and the lint-only run likewise).
    result = run_gates(alternates_chain[-1], only=[gate], extra_env=fake_tools.env())

    assert result.report is not None, result.output
    assert gate_result(result.report, gate)["status"] == "pass", result.output
    assert gate_findings(result.report, gate) == []
    assert result.returncode == 0, result.output


# The files every scenario holds; the scenario adds .gitattributes files.
ATTRIBUTE_FILES: dict[str, bytes] = {
    "a.txt": b"one\ntwo\n",
    "z.log": b"log\nline\n",
    "dir/b.dat": b"alpha\nbeta\n",
    "dir/sub/c.md": b"# title\nbody\n",
    "x/f.dat": b"x\ny\n",
    "y/f.dat": b"u\nv\n",
    "bin.bin": b"\x00\x01\n\x02\n",
}
NESTED_ATTRIBUTES: dict[str, str] = {
    ".gitattributes": "*.txt text\n*.log -text\n",
    "dir/.gitattributes": "*.dat -text\nc.md text eol=lf\n",
    "dir/sub/.gitattributes": "*.md binary\n",
    "x/.gitattributes": "*.dat text\n",
}
ATTRIBUTE_SCENARIOS: dict[str, dict[str, str]] = {
    "root-only": {".gitattributes": "*.dat -text\n*.txt text eol=crlf\n*.log binary\n"},
    "nested": NESTED_ATTRIBUTES,
    "several-different-and-an-empty-one": {
        ".gitattributes": "* text=auto\n*.dat -text\n",
        "x/.gitattributes": "*.dat text\n",
        "y/.gitattributes": "*.dat -text\n",
        "dir/.gitattributes": "",
        "dir/sub/.gitattributes": "# only a comment\n",
    },
    "macro-in-the-root-file": {
        ".gitattributes": (
            "[attr]mybinary -text -diff\n*.dat mybinary\n*.md mybinary\n*.txt text\n"
        ),
        "dir/.gitattributes": "b.dat text\n",
    },
}


def hash_blob(repo: Path, data: bytes) -> str:
    proc = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        cwd=repo,
        input=data,
        capture_output=True,
        env=scrubbed_env(),
        timeout=120,
        check=True,
    )
    return proc.stdout.decode("ascii").strip()


def build_attribute_repo(
    path: Path, attributes: dict[str, str], *, sha256: bool = False, link: bool = False
) -> Repo:
    """A repository holding ATTRIBUTE_FILES and the given .gitattributes files.

    With `link`, the root .gitattributes is a symbolic link entry (mode 120000) to the
    file attrs.cfg, which holds the root rules; the working tree has what git writes.
    """
    path.mkdir(parents=True)
    options = ["--object-format=sha256"] if sha256 else []
    git(path, "init", "-q", "-b", "main", *options)
    git(path, "config", "core.autocrlf", "false")
    repo = Repo(path)
    files: dict[str, str | bytes] = {}
    files.update(ATTRIBUTE_FILES)
    if link:
        files["attrs.cfg"] = attributes[".gitattributes"]
        files.update({k: v for k, v in attributes.items() if k != ".gitattributes"})
        commit_files(repo, files, "files")
        sha = hash_blob(path, b"attrs.cfg")
        git(
            path, "update-index", "--add", "--cacheinfo", f"120000,{sha},.gitattributes"
        )
        git(path, "commit", "-q", "-m", "link")
        git(path, "checkout", "--", ".gitattributes")
    else:
        files.update(attributes)
        commit_files(repo, files, "files")
    return repo


def reference_text_files(source: Path, tmp_path: Path) -> tuple[set[str], set[str]]:
    """(text, not text) among the tracked files, as git itself says.

    A clone with no history shared with `source` and no working tree; its index is read
    from HEAD; git reads attributes from that index only (no system or global file).
    """
    reference = tmp_path / "reference"
    git(
        tmp_path,
        "clone",
        "-q",
        "--no-checkout",
        "--no-hardlinks",
        str(source),
        "reference",
    )
    git(reference, "read-tree", "HEAD")
    paths = git(reference, "ls-files").stdout.splitlines()
    empty = tmp_path / "empty.gitconfig"
    empty.write_bytes(b"")
    proc = subprocess.run(
        ["git", "check-attr", "--cached", "-z", "--stdin", "text", "crlf", "eol"],
        cwd=reference,
        input="".join(f"{name}\0" for name in paths).encode(),
        capture_output=True,
        env=scrubbed_env(
            {
                "GIT_ATTR_NOSYSTEM": "1",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(empty),
            }
        ),
        timeout=120,
        check=True,
    )
    fields = proc.stdout.decode("utf-8").split("\0")[:-1]
    values: dict[str, dict[str, str]] = {}
    for number in range(0, len(fields), 3):
        name, attribute, value = fields[number : number + 3]
        values.setdefault(name, {})[attribute] = value
    text: set[str] = set()
    binary: set[str] = set()
    for name in paths:
        if name.endswith(".gitattributes"):
            continue
        blob = (source / name).read_bytes()
        found = values[name]
        decided = [
            state for state in (found["text"], found["crlf"]) if state != "unspecified"
        ]
        if decided:
            is_text = decided[0] in ("set", "input") or (
                decided[0] == "auto" and b"\0" not in blob
            )
        else:
            is_text = found["eol"] in ("lf", "crlf") or b"\0" not in blob
        (text if is_text else binary).add(name)
    return text, binary


def flagged_after_crlf_flip(repo: Repo, work: Path) -> set[str]:
    """Rewrite every file (but the attribute files) with CRLF; what the snapshot flags."""
    for name in ATTRIBUTE_FILES:
        path = repo.path / name
        data = path.read_bytes()
        path.write_bytes(data.replace(b"\n", b"\r\n"))
    try:
        snapshot_of(repo.path, work)
    except GateError as exc:
        return {
            item.path
            for item in exc.findings
            if item.rule == "checkout.modified" and item.path is not None
        }
    return set()


def assert_head_attributes_decide(repo: Repo, tmp_path: Path) -> None:
    text, binary = reference_text_files(repo.path, tmp_path / "git")
    assert text and binary, "the scenario must hold both kinds of file"
    flagged = flagged_after_crlf_flip(repo, tmp_path / "work")
    # A file git calls text may have CRLF on disk; any other must match byte for byte.
    assert flagged == binary, (
        f"flagged {sorted(flagged)}, git says binary {sorted(binary)}"
    )


@pytest.mark.parametrize("scenario", list(ATTRIBUTE_SCENARIOS))
def test_head_attributes_still_decide_which_files_are_text(
    tmp_path: Path, scenario: str
) -> None:
    # Control: today and after the fix, CRLF is accepted exactly for what git calls text.
    (tmp_path / "git").mkdir()
    repo = build_attribute_repo(tmp_path / "repo", ATTRIBUTE_SCENARIOS[scenario])

    assert_head_attributes_decide(repo, tmp_path)


def test_a_gitattributes_that_is_a_symbolic_link_entry_is_read_as_git_reads_it(
    tmp_path: Path,
) -> None:
    # Control: the root .gitattributes is a link entry at HEAD (to attrs.cfg, which holds
    # *.dat -text and *.txt text), beside a regular one in dir/. Whatever git decides
    # about it, the gates decide the same.
    (tmp_path / "git").mkdir()
    attributes = {".gitattributes": "*.dat -text\n*.txt text\n"}
    attributes["dir/.gitattributes"] = "*.md -text\n"
    repo = build_attribute_repo(tmp_path / "repo", attributes, link=True)
    assert git(repo.path, "ls-files", "-s", ".gitattributes").stdout.startswith(
        "120000"
    )

    assert_head_attributes_decide(repo, tmp_path)


def test_head_attributes_decide_in_a_sha256_repository(tmp_path: Path) -> None:
    # Control: the same nested rules in a repository with another object format.
    (tmp_path / "git").mkdir()
    repo = build_attribute_repo(tmp_path / "repo", NESTED_ATTRIBUTES, sha256=True)
    assert (
        git(repo.path, "rev-parse", "--show-object-format").stdout.strip() == "sha256"
    )

    assert_head_attributes_decide(repo, tmp_path)


# --- adversarial review: the number of git processes does not grow with the files --------
# 60 folders, each with its own, different .gitattributes, are read with the same number
# of git processes as 5 are. Every process started while the snapshot is taken is
# counted (all of them go through subprocess.Popen); no timing is asserted.
class CountingPopen(subprocess.Popen[Any]):
    started: ClassVar[list[str]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        argv = cast("object", args[0] if args else kwargs.get("args"))
        if isinstance(argv, str):
            first = argv
        else:
            first = str(next(iter(cast("Sequence[object]", argv)), ""))
        CountingPopen.started.append(Path(first).stem.lower())
        super().__init__(*args, **kwargs)


def folders_with_attributes(path: Path, folders: int) -> Repo:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    files: dict[str, str | bytes] = {}
    for number in range(folders):
        rules = [
            f"*.txt {'text' if number % 2 else '-text'}",
            f"*.dat {'text eol=lf' if number % 3 else 'binary'}",
            f"# folder {number}",
        ]
        files[f"d{number:03d}/.gitattributes"] = "\n".join(rules) + "\n"
        files[f"d{number:03d}/a.txt"] = f"a {number}\nb\n"
        files[f"d{number:03d}/b.dat"] = f"c {number}\nd\n"
    repo = Repo(path)
    commit_files(repo, files)
    return repo


def git_processes_for(
    tmp_path: Path, folders: int, monkeypatch: pytest.MonkeyPatch
) -> int:
    repo = folders_with_attributes(tmp_path / f"repo-{folders}", folders)
    with monkeypatch.context() as patched:
        CountingPopen.started = []
        patched.setattr(subprocess, "Popen", CountingPopen)
        snapshot_of(repo.path, tmp_path / f"work-{folders}")
    return len(CountingPopen.started)


def test_the_git_processes_started_do_not_grow_with_the_number_of_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    few = git_processes_for(tmp_path, 5, monkeypatch)
    many = git_processes_for(tmp_path, 60, monkeypatch)

    assert few > 0, "no process was counted"
    # A fixed number of commands (a batch for all blobs, one check-attr for all paths,
    # one hash-object or update-index for all attribute files) serves any number of files;
    # a small slack allows a command to be split in two.
    assert many <= few + 2, f"{few} processes for 5 folders, {many} for 60"
