"""S0-7 comments and CI: upsert by marker, comments() bodies, and ci(sha) states.

comment and comments run through LocalPrHost and GhPrHost. ci runs through GhPrHost
only (A8 in prs_support.py): LocalPrHost has no checks to read.
"""

from pathlib import Path

import pytest
from prs_support import (
    BRANCH,
    FACTORY,
    REPO,
    STORY,
    FakeGh,
    check_run,
    make_fake_gh,
)

from grithstow.prs import GhPrHost, LocalPrHost, PrError, PrHost, PullRequest
from grithstow.worktrees import Worktree

HEAD = "a" * 40
OTHER_SHA = "b" * 40
MARKER = "<!-- grithstow-test-marker -->"
OTHER_MARKER = "<!-- grithstow-other-marker -->"


def worktree_at(path: Path) -> Worktree:
    return Worktree(
        project=FACTORY,
        story_id=STORY,
        path=path,
        branch=BRANCH,
        base_ref="phase/p1",
        base_sha="0" * 40,
        touches=(),
    )


@pytest.fixture(params=["local", "gh"])
def host_and_pr(
    request: pytest.FixtureRequest, tmp_path: Path
) -> tuple[PrHost, PullRequest]:
    if request.param == "local":
        (tmp_path / "prs").mkdir()
        host: PrHost = LocalPrHost(tmp_path / "prs")
    else:
        fake: FakeGh = make_fake_gh(tmp_path, heads={BRANCH: HEAD})
        host = GhPrHost(REPO, program=fake.launcher, timeout_s=30.0)
    pr = host.open_draft(
        worktree_at(tmp_path / "worktree"), f"{STORY}: PR opener", "body"
    )
    return host, pr


def test_second_comment_with_the_same_marker_edits_the_first(
    host_and_pr: tuple[PrHost, PullRequest],
) -> None:
    host, pr = host_and_pr
    host.comment(pr, MARKER, f"{MARKER}\nfirst body")
    host.comment(pr, MARKER, f"{MARKER}\nsecond body")

    bodies = host.comments(pr)
    assert isinstance(bodies, tuple)
    assert all(isinstance(body, str) for body in bodies)
    marked = [body for body in bodies if MARKER in body]
    assert len(marked) == 1
    assert "second body" in marked[0]
    assert "first body" not in " ".join(bodies)


def test_comments_with_other_markers_are_kept_apart(
    host_and_pr: tuple[PrHost, PullRequest],
) -> None:
    host, pr = host_and_pr
    host.comment(pr, MARKER, f"{MARKER}\nfirst")
    host.comment(pr, OTHER_MARKER, f"{OTHER_MARKER}\nother")
    host.comment(pr, MARKER, f"{MARKER}\nfirst, edited")

    bodies = host.comments(pr)
    assert len(bodies) == 2
    assert any("first, edited" in body for body in bodies)
    assert any("other" in body and OTHER_MARKER in body for body in bodies)


CI_CASES = [
    pytest.param([], "none", id="no_checks"),
    pytest.param([("queued", None)], "pending", id="queued"),
    pytest.param([("in_progress", None)], "pending", id="in_progress"),
    pytest.param([("completed", "success")], "success", id="success"),
    pytest.param(
        [("completed", "success"), ("completed", "success")],
        "success",
        id="all_success",
    ),
    pytest.param([("completed", "failure")], "failure", id="failure"),
    pytest.param([("completed", "cancelled")], "failure", id="cancelled_is_failure"),
    pytest.param([("completed", "skipped")], "failure", id="skipped_is_failure"),
    pytest.param(
        [("completed", "success"), ("completed", "skipped")],
        "failure",
        id="one_skipped_among_success",
    ),
]


@pytest.mark.parametrize(("runs", "expected"), CI_CASES)
def test_ci_maps_the_check_runs_of_the_sha_to_one_state(
    tmp_path: Path, runs: list[tuple[str, str | None]], expected: str
) -> None:
    checks = [check_run(status, conclusion) for status, conclusion in runs]
    fake = make_fake_gh(tmp_path, heads={BRANCH: HEAD}, check_runs={HEAD: checks})
    host = GhPrHost(REPO, program=fake.launcher, timeout_s=30.0)

    assert host.ci(HEAD) == expected


def test_ci_reads_only_the_sha_it_is_given(tmp_path: Path) -> None:
    fake = make_fake_gh(
        tmp_path,
        heads={BRANCH: HEAD},
        check_runs={HEAD: [check_run("completed", "success")]},
    )
    host = GhPrHost(REPO, program=fake.launcher, timeout_s=30.0)

    assert host.ci(HEAD) == "success"
    assert host.ci(OTHER_SHA) == "none"


def test_ci_refuses_a_conclusion_it_does_not_know(tmp_path: Path) -> None:
    fake = make_fake_gh(
        tmp_path,
        heads={BRANCH: HEAD},
        check_runs={HEAD: [check_run("completed", "mystery")]},
    )
    host = GhPrHost(REPO, program=fake.launcher, timeout_s=30.0)

    with pytest.raises(PrError):
        host.ci(HEAD)
