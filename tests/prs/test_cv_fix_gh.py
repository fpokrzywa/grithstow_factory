"""CV-fix B: GhPrHost refusals, program lookup and response checks; the CLI's GitHub hosts.

Every gh call goes through the fake launcher (prs_support.make_fake_gh) or through a
replaced _execute or _run. No test starts the real gh and none uses the network.
"""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from prs_support import (
    BASE_REF,
    BRANCH,
    REPO,
    FakeGh,
    check_run,
    make_fake_gh,
    worktree_for,
)

from grithstow.prs import GhPrHost, PrError, PullRequest
from grithstow.prs import gh as gh_module
from grithstow.prs.data import comment_body

entry: ModuleType = importlib.import_module("grithstow.__main__")

HEAD = "a" * 40
OTHER = "b" * 40
MARKER = "<!-- cv-fix-marker -->"
PR_URL = f"https://forge.invalid/{REPO}/pull/1"
PR = PullRequest(
    ref=PR_URL,
    head_branch=BRANCH,
    base_branch=BASE_REF,
    head_sha=HEAD,
    draft=True,
    state="open",
)


@pytest.fixture(autouse=True)
def scratch_under_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """gh scratch folders are made under the test's own tmp_path, never the host temp."""
    scratch = tmp_path / "gh-scratch"
    scratch.mkdir()
    monkeypatch.setattr(gh_module, "gettempdir", lambda: str(scratch))
    return scratch


def host_for(fake: FakeGh) -> GhPrHost:
    return GhPrHost(REPO, program=fake.launcher, timeout_s=30.0)


def answer(**fields: Any) -> str:
    base: dict[str, Any] = {
        "number": 1,
        "url": PR_URL,
        "title": "t",
        "headRefName": BRANCH,
        "baseRefName": BASE_REF,
        "headRefOid": HEAD,
        "isDraft": True,
        "state": "OPEN",
    }
    return json.dumps({**base, **fields})


# ------------------------------------------------------------------ constructor


@pytest.mark.parametrize(
    "repo", ["", "no-slash", "owner/..", "owner/.", "-owner/repo", "a/b/c"]
)
def test_an_invalid_repository_is_refused(repo: str) -> None:
    with pytest.raises(PrError, match="Invalid GitHub repository"):
        GhPrHost(repo)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_an_invalid_timeout_is_refused(timeout: float) -> None:
    with pytest.raises(PrError, match="Invalid gh timeout"):
        GhPrHost(REPO, timeout_s=timeout)


# ---------------------------------------------------------------- _run lookups


class Recorder:
    def __init__(self) -> None:
        self.programs: list[Path] = []
        self.envs: list[dict[str, str]] = []
        self.args: list[list[str]] = []


def record_execute(monkeypatch: pytest.MonkeyPatch, reply: bytes = b"[]") -> Recorder:
    seen = Recorder()

    def execute(
        self: GhPrHost,
        program: Path,
        args: list[str],
        cwd: Path,
        env: dict[str, str],
        payload: bytes,
        *,
        draft: bool,
    ) -> bytes:
        seen.programs.append(program)
        seen.envs.append(env)
        seen.args.append(args)
        return reply

    monkeypatch.setattr(GhPrHost, "_execute", execute)
    return seen


def make_gh(folder: Path) -> Path:
    folder.mkdir(parents=True)
    program = folder / ("gh.exe" if os.name == "nt" else "gh")
    program.write_bytes(b"#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    return program


def test_gh_is_found_on_the_first_search_entry_that_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    program = make_gh(tmp_path / "tools")
    monkeypatch.setenv("PATH", os.pathsep.join([str(empty), str(program.parent)]))
    seen = record_execute(monkeypatch)

    assert GhPrHost(REPO).find(BRANCH) is None

    assert seen.programs == [program]
    assert seen.envs[0]["PATH"].split(os.pathsep) == [str(empty), str(program.parent)]
    assert seen.envs[0]["GH_PROMPT_DISABLED"] == "1"
    assert seen.args[0][:2] == ["pr", "list"]


def test_a_missing_gh_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    seen = record_execute(monkeypatch)

    with pytest.raises(PrError, match="Could not locate gh"):
        GhPrHost(REPO).find(BRANCH)

    assert seen.programs == []


def test_a_program_that_is_not_a_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = record_execute(monkeypatch)

    with pytest.raises(PrError, match="absolute program outside checkouts"):
        GhPrHost(REPO, program=tmp_path / "absent-gh").find(BRANCH)

    assert seen.programs == []


def test_a_relative_program_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = record_execute(monkeypatch)

    with pytest.raises(PrError, match="absolute program outside checkouts"):
        GhPrHost(REPO, program="gh").find(BRANCH)

    assert seen.programs == []


def test_a_program_inside_a_checkout_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    program = make_gh(checkout / "bin")
    seen = record_execute(monkeypatch)

    with pytest.raises(PrError, match="absolute program outside checkouts"):
        GhPrHost(REPO, program=program).find(BRANCH)

    assert seen.programs == []


def test_a_temporary_directory_inside_a_checkout_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    (scratch / ".git").mkdir(parents=True)
    monkeypatch.setattr(gh_module, "gettempdir", lambda: str(scratch))
    seen = record_execute(monkeypatch)
    program = make_gh(tmp_path / "tools")

    with pytest.raises(PrError, match="temporary directory outside checkouts"):
        GhPrHost(REPO, program=program).find(BRANCH)

    assert seen.programs == []


# ------------------------------------------------------------ output handling


def test_a_diagnostic_over_the_size_limit_is_refused(tmp_path: Path) -> None:
    fake = make_fake_gh(tmp_path, fail={"pr list": {"code": 1, "stderr": "x" * 5000}})

    with pytest.raises(PrError, match="output exceeds the size limit"):
        host_for(fake).find(BRANCH)


def test_a_failed_call_is_reported_without_its_diagnostic(tmp_path: Path) -> None:
    fake = make_fake_gh(
        tmp_path, fail={"pr list": {"code": 1, "stderr": "secret-looking detail"}}
    )

    with pytest.raises(PrError, match="gh failed to complete") as caught:
        host_for(fake).find(BRANCH)

    assert "secret-looking detail" not in str(caught.value)


# ----------------------------------------------- scripted gh answers (no process)


class Script:
    """Answers each _run by its first two words; records every call."""

    def __init__(self, replies: dict[str, str]) -> None:
        self.replies = replies
        self.calls: list[list[str]] = []


def script(monkeypatch: pytest.MonkeyPatch, replies: dict[str, str]) -> Script:
    scripted = Script(replies)

    def run(
        self: GhPrHost,
        args: list[str],
        *,
        body: str | None = None,
        payload: bytes = b"",
        worktree: Path | None = None,
        draft: bool = False,
    ) -> bytes:
        scripted.calls.append(args)
        return scripted.replies[" ".join(args[:2])].encode()

    monkeypatch.setattr(GhPrHost, "_run", run)
    return scripted


def listing(*rows: str) -> dict[str, str]:
    return {"pr list": "[" + ",".join(rows) + "]"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("OPEN", "open"), ("Closed", "closed"), ("MERGED", "merged")],
)
def test_find_maps_each_pr_state(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    script(monkeypatch, listing(answer(state=raw)))

    pr = GhPrHost(REPO).find(BRANCH)

    assert pr is not None
    assert pr.state == expected
    assert pr.head_sha == HEAD


def test_find_refuses_an_unknown_pr_state(monkeypatch: pytest.MonkeyPatch) -> None:
    script(monkeypatch, listing(answer(state="WEIRD")))

    with pytest.raises(PrError, match="Invalid PR state"):
        GhPrHost(REPO).find(BRANCH)


def test_find_refuses_a_pr_without_a_base_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script(monkeypatch, listing(answer(baseRefName="")))

    with pytest.raises(PrError, match="Invalid PR fields"):
        GhPrHost(REPO).find(BRANCH)


def test_find_refuses_a_pr_whose_head_is_not_a_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script(monkeypatch, listing(answer(headRefOid="not-a-sha")))

    with pytest.raises(PrError, match="Invalid PR fields"):
        GhPrHost(REPO).find(BRANCH)


@pytest.mark.parametrize("branch", ["", "-flag"])
def test_find_refuses_an_unsafe_branch_without_calling_gh(
    monkeypatch: pytest.MonkeyPatch, branch: str
) -> None:
    scripted = script(monkeypatch, {})

    with pytest.raises(PrError, match="Invalid PR branch"):
        GhPrHost(REPO).find(branch)

    assert scripted.calls == []


def test_find_refuses_a_pr_that_belongs_to_another_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script(monkeypatch, listing(answer(headRefName="story/other")))

    with pytest.raises(PrError, match="another branch"):
        GhPrHost(REPO).find(BRANCH)


# ------------------------------------------------------------------ open_draft


@pytest.mark.parametrize("title", ["", "-title"])
def test_open_draft_refuses_an_unsafe_title_without_calling_gh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    scripted = script(monkeypatch, {})

    with pytest.raises(PrError, match="Invalid PR creation arguments"):
        GhPrHost(REPO).open_draft(worktree_for(tmp_path / "wt"), title, "body")

    assert scripted.calls == []


def test_open_draft_refuses_a_created_pr_that_is_not_a_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripted = script(
        monkeypatch,
        {"pr create": PR_URL + "\n", "pr view": answer(isDraft=False, title="plain")},
    )

    with pytest.raises(PrError, match="does not match the requested draft"):
        GhPrHost(REPO).open_draft(worktree_for(tmp_path / "wt"), "title", "body")

    assert [call[:2] for call in scripted.calls] == [["pr", "create"], ["pr", "view"]]


def test_open_draft_returns_the_matching_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script(monkeypatch, {"pr create": PR_URL + "\n", "pr view": answer()})

    pr = GhPrHost(REPO).open_draft(worktree_for(tmp_path / "wt"), "title", "body")

    assert pr == PR


# -------------------------------------------------------------------- comments


def rows_reply(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {"api repos/" + REPO + "/issues/1/comments?per_page=100": json.dumps(rows)}


def test_comments_refuses_a_listing_that_may_be_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [{"id": index + 1, "body": "x"} for index in range(100)]
    script(monkeypatch, rows_reply(rows))

    with pytest.raises(PrError, match="may be incomplete"):
        GhPrHost(REPO).comments(PR)


def test_comments_returns_the_bodies_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"id": 5, "body": "one"}, {"id": 6, "body": "two"}]
    script(monkeypatch, rows_reply(rows))

    assert GhPrHost(REPO).comments(PR) == ("one", "two")


def test_comment_refuses_a_duplicate_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"id": 5, "body": f"{MARKER}\nfirst"},
        {"id": 6, "body": f"{MARKER}\nsecond"},
    ]
    scripted = script(monkeypatch, rows_reply(rows))

    with pytest.raises(PrError, match="Duplicate PR comment marker"):
        GhPrHost(REPO).comment(PR, MARKER, "new")

    assert len(scripted.calls) == 1
    assert "--method" not in scripted.calls[0]


def test_comment_refuses_a_response_with_another_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script(
        monkeypatch,
        {**rows_reply([]), "api --method": json.dumps({"id": 9, "body": "different"})},
    )

    with pytest.raises(PrError, match="does not match the update"):
        GhPrHost(REPO).comment(PR, MARKER, "new")


def test_comment_refuses_an_update_response_for_another_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = json.dumps({"id": 99, "body": comment_body(MARKER, "new")})
    script(
        monkeypatch,
        {**rows_reply([{"id": 5, "body": f"{MARKER}\nold"}]), "api --method": reply},
    )

    with pytest.raises(PrError, match="does not match the update"):
        GhPrHost(REPO).comment(PR, MARKER, "new")


def test_comment_patches_the_marked_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = json.dumps({"id": 5, "body": comment_body(MARKER, "new")})
    scripted = script(
        monkeypatch,
        {**rows_reply([{"id": 5, "body": f"{MARKER}\nold"}]), "api --method": reply},
    )

    GhPrHost(REPO).comment(PR, MARKER, "new")

    sent = scripted.calls[-1]
    assert sent[sent.index("--method") + 1] == "PATCH"
    assert f"repos/{REPO}/issues/comments/5" in sent


# -------------------------------------------------------------------------- ci


def runs_reply(*runs: dict[str, Any]) -> dict[str, str]:
    path = f"api repos/{REPO}/commits/{HEAD}/check-runs?per_page=100"
    return {path: json.dumps({"check_runs": list(runs)})}


def test_ci_refuses_a_sha_that_is_not_a_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    scripted = script(monkeypatch, {})

    with pytest.raises(PrError, match="Invalid check-run SHA"):
        GhPrHost(REPO).ci("not-a-sha")

    assert scripted.calls == []


def test_ci_refuses_a_listing_that_may_be_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script(monkeypatch, runs_reply(*[check_run("completed", "success")] * 100))

    with pytest.raises(PrError, match="may be incomplete"):
        GhPrHost(REPO).ci(HEAD)


def test_ci_refuses_a_run_that_belongs_to_another_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = {**check_run("completed", "success"), "head_sha": OTHER}
    script(monkeypatch, runs_reply(run))

    with pytest.raises(PrError, match="another commit"):
        GhPrHost(REPO).ci(HEAD)


def test_ci_accepts_a_run_for_the_same_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    run = {**check_run("completed", "success"), "head_sha": HEAD}
    script(monkeypatch, runs_reply(run))

    assert GhPrHost(REPO).ci(HEAD) == "success"


# ------------------------------------------------------ the CLI's GitHub hosts


def test_the_cli_host_reports_no_check_runs_as_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script(monkeypatch, runs_reply())

    assert entry._GitHubHost(REPO).ci(HEAD) == "pending"


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        (check_run("completed", "success"), "success"),
        (check_run("completed", "failure"), "failure"),
        (check_run("in_progress", None), "pending"),
    ],
)
def test_the_cli_host_passes_other_check_states_through(
    monkeypatch: pytest.MonkeyPatch, run: dict[str, Any], expected: str
) -> None:
    script(monkeypatch, runs_reply(run))

    assert entry._GitHubHost(REPO).ci(HEAD) == expected


def patch_run(
    monkeypatch: pytest.MonkeyPatch, reply: object
) -> list[tuple[list[str], Path | None]]:
    calls: list[tuple[list[str], Path | None]] = []

    def run(
        self: GhPrHost,
        args: list[str],
        *,
        body: str | None = None,
        payload: bytes = b"",
        worktree: Path | None = None,
        draft: bool = False,
    ) -> bytes:
        calls.append((args, worktree))
        return json.dumps(reply).encode()

    monkeypatch.setattr(GhPrHost, "_run", run)
    return calls


def test_story_head_returns_the_sha_of_the_exact_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        {"ref": f"refs/heads/{BRANCH}-extra", "object": {"sha": OTHER}},
        {"ref": f"refs/heads/{BRANCH}", "object": {"sha": HEAD}},
    ]
    calls = patch_run(monkeypatch, rows)
    worktree = worktree_for(tmp_path / "wt")

    assert entry._GitHubHost(REPO).story_head(worktree) == HEAD
    assert calls == [
        (["api", f"repos/{REPO}/git/matching-refs/heads/{BRANCH}"], worktree.path)
    ]


def test_story_head_is_none_when_only_longer_branches_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [{"ref": f"refs/heads/{BRANCH}-extra", "object": {"sha": OTHER}}]
    patch_run(monkeypatch, rows)

    assert entry._GitHubHost(REPO).story_head(worktree_for(tmp_path / "wt")) is None


def test_the_review_host_leaves_review_comments_to_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted: list[tuple[str, str]] = []

    def comment(self: GhPrHost, pr: PullRequest, marker: str, body: str) -> None:
        posted.append((marker, body))

    monkeypatch.setattr(GhPrHost, "comment", comment)
    host = entry._ReviewHost(REPO)

    host.comment(PR, "<!-- grithstow:review:abc -->", "verdict")
    host.comment(PR, MARKER, "status")

    assert posted == [(MARKER, "status")]
