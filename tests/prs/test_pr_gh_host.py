"""S0-7 GhPrHost: exact gh calls, strict parsing, and the safety rules.

Every call goes through the fake launcher (prs_support.make_fake_gh), never the real gh.
Assumes A7 to A9 in prs_support.py: the subcommands, the JSON fields and the body routes.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from prs_support import (
    BASE_REF,
    BRANCH,
    FACTORY,
    REPO,
    STORY,
    FakeGh,
    make_fake_gh,
    pr_entry,
    with_file_placeholder,
)

from grithstow.prs import GhPrHost, PrError, PullRequest
from grithstow.worktrees import Worktree

HEAD = "a" * 40
MARKER = "<!-- grithstow-test-marker -->"
TOKEN = "canary-token-7f3a91"  # a marker, not a credential: it must never reach argv or errors
POISON = ("PYTHONPATH", "BASH_ENV", "GIT_DIR", "GRITHSTOW_TEST_POISON")
FORBIDDEN = frozenset(
    {
        "--web",
        "-w",
        "merge",
        "review",
        "close",
        "delete",
        "--approve",
        "--admin",
        "--delete-branch",
    }
)
TRICKY_BODY = (
    'Markdown **bold**, "quotes", `backticks` and a [link](#x)\n'
    "## Heading é 漢字 — ok\n"
    "<!-- comment --> @someone $HOME %PATH% & | > < \\ !bang\n"
    "last line with a trailing newline\n"
)


def host_for(fake: FakeGh) -> GhPrHost:
    return GhPrHost(REPO, program=fake.launcher, timeout_s=30.0)


def worktree_for(path: Path) -> Worktree:
    return Worktree(
        project=FACTORY,
        story_id=STORY,
        path=path,
        branch=BRANCH,
        base_ref=BASE_REF,
        base_sha="0" * 40,
        touches=(),
    )


def json_flag_split(argv: list[str]) -> tuple[list[str], set[str]]:
    index = argv.index("--json")
    return argv[: index + 1], set(argv[index + 1].split(","))


@pytest.fixture
def fake(tmp_path: Path) -> FakeGh:
    return make_fake_gh(tmp_path, heads={BRANCH: HEAD})


def test_find_is_one_pr_list_call_for_the_head_branch(fake: FakeGh) -> None:
    assert host_for(fake).find(BRANCH) is None

    prefix, fields = json_flag_split(fake.argv_list()[0])
    assert prefix == [
        "pr",
        "list",
        "--repo",
        REPO,
        "--head",
        BRANCH,
        "--state",
        "all",
        "--json",
    ]
    assert {"number", "url", "headRefName", "headRefOid", "isDraft", "state"} <= fields


def test_find_maps_the_pr_to_a_pull_request(tmp_path: Path) -> None:
    fake = make_fake_gh(tmp_path, heads={BRANCH: HEAD}, prs=[pr_entry(7)])
    pr = host_for(fake).find(BRANCH)

    assert pr == PullRequest(
        ref=f"https://forge.invalid/{REPO}/pull/7",
        head_branch=BRANCH,
        base_branch=BASE_REF,
        head_sha=HEAD,
        draft=False,
        state="open",
    )


def test_open_draft_sends_the_body_by_file_and_the_title_by_argv(
    fake: FakeGh, tmp_path: Path
) -> None:
    title = f"{STORY}: PR opener"
    pr = host_for(fake).open_draft(
        worktree_for(tmp_path / "worktree"), title, TRICKY_BODY
    )

    calls = fake.argv_list()
    create_index = next(i for i, a in enumerate(calls) if a[:2] == ["pr", "create"])
    assert with_file_placeholder(calls[create_index]) == [
        "pr",
        "create",
        "--repo",
        REPO,
        "--draft",
        "--base",
        BASE_REF,
        "--head",
        BRANCH,
        "--title",
        title,
        "--body-file",
        "<FILE>",
    ]
    assert fake.calls()[create_index]["body_file"] == TRICKY_BODY
    assert TRICKY_BODY not in " ".join(calls[create_index])

    view = next(a for a in calls if a[:2] == ["pr", "view"])
    assert view[2] == pr.ref
    assert view[3:5] == ["--repo", REPO]
    assert pr.draft is True


def test_update_edits_the_body_by_file(fake: FakeGh, tmp_path: Path) -> None:
    host = host_for(fake)
    pr = host.open_draft(
        worktree_for(tmp_path / "worktree"), f"{STORY}: PR opener", "first"
    )
    host.update(pr, body=TRICKY_BODY)

    last = fake.argv_list()[-1]
    assert with_file_placeholder(last) == [
        "pr",
        "edit",
        pr.ref,
        "--repo",
        REPO,
        "--body-file",
        "<FILE>",
    ]
    assert fake.calls()[-1]["body_file"] == TRICKY_BODY
    assert TRICKY_BODY not in " ".join(last)


def test_comment_posts_json_on_stdin_and_comments_lists_the_bodies(
    fake: FakeGh, tmp_path: Path
) -> None:
    host = host_for(fake)
    pr = host.open_draft(
        worktree_for(tmp_path / "worktree"), f"{STORY}: PR opener", "body"
    )
    number = pr.ref.rsplit("/", 1)[1]
    text = f"{MARKER}\n{TRICKY_BODY}"

    host.comment(pr, MARKER, text)
    post = fake.calls()[-1]
    assert post["argv"] == [
        "api",
        "--method",
        "POST",
        f"repos/{REPO}/issues/{number}/comments",
        "--input",
        "-",
    ]
    assert json.loads(post["stdin"]) == {"body": text}
    assert MARKER not in " ".join(post["argv"])

    host.comments(pr)
    listing = fake.argv_list()[-1]
    assert listing[0] == "api"
    assert listing[1].startswith(f"repos/{REPO}/issues/{number}/comments")
    assert len(listing) == 2


def test_ci_is_one_check_runs_call_for_the_sha(fake: FakeGh) -> None:
    assert host_for(fake).ci(HEAD) == "none"
    argv = fake.argv_list()[-1]
    assert argv[0] == "api"
    assert argv[1].startswith(f"repos/{REPO}/commits/{HEAD}/check-runs")
    assert len(argv) == 2


def test_no_call_is_web_merge_review_close_or_delete(
    fake: FakeGh, tmp_path: Path
) -> None:
    host = host_for(fake)
    pr = host.open_draft(
        worktree_for(tmp_path / "worktree"), f"{STORY}: PR opener", "body"
    )
    host.update(pr, body="second body")
    host.comment(pr, MARKER, f"{MARKER}\nnote")
    host.comments(pr)
    host.ci(HEAD)
    host.find(BRANCH)

    calls = fake.argv_list()
    assert calls
    for argv in calls:
        assert not FORBIDDEN & set(argv), argv


@pytest.mark.parametrize(
    "knobs",
    [
        pytest.param(
            {"fail": {"pr list": {"code": 1, "stderr": "HTTP 500"}}}, id="exit_1"
        ),
        pytest.param({"raw": {"pr list": "not json at all"}}, id="unreadable_json"),
        pytest.param(
            {"raw": {"pr list": json.dumps({"number": 1})}}, id="object_not_list"
        ),
        pytest.param(
            {"raw": {"pr list": json.dumps([{"number": 1}])}}, id="missing_fields"
        ),
    ],
)
def test_gh_answers_that_cannot_be_read_strictly_are_a_pr_error(
    tmp_path: Path, knobs: dict[str, Any]
) -> None:
    fake = make_fake_gh(tmp_path, heads={BRANCH: HEAD}, **knobs)
    with pytest.raises(PrError):
        host_for(fake).find(BRANCH)


def test_a_slow_gh_is_a_pr_error(tmp_path: Path) -> None:
    fake = make_fake_gh(tmp_path, heads={BRANCH: HEAD}, sleep=2)
    slow = GhPrHost(REPO, program=fake.launcher, timeout_s=0.5)
    with pytest.raises(PrError):
        slow.find(BRANCH)


def test_two_prs_for_one_branch_are_a_pr_error(tmp_path: Path) -> None:
    fake = make_fake_gh(tmp_path, heads={BRANCH: HEAD}, prs=[pr_entry(1), pr_entry(2)])
    with pytest.raises(PrError):
        host_for(fake).find(BRANCH)


def test_a_pr_of_another_repository_is_a_pr_error(tmp_path: Path) -> None:
    fake = make_fake_gh(
        tmp_path,
        heads={BRANCH: HEAD},
        prs=[pr_entry(1)],
        foreign_repo="other-owner/other-app",
    )
    with pytest.raises(PrError):
        host_for(fake).find(BRANCH)


def test_the_token_never_reaches_argv_or_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    fake = make_fake_gh(
        tmp_path,
        heads={BRANCH: HEAD},
        fail={"pr list": {"code": 1, "stderr": "auth failed"}},
        leak_env="GH_TOKEN",
    )
    with pytest.raises(PrError) as info:
        host_for(fake).find(BRANCH)

    assert TOKEN not in str(info.value)
    assert all(TOKEN not in " ".join(argv) for argv in fake.argv_list())


def test_gh_gets_an_allow_listed_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in POISON:
        monkeypatch.setenv(name, "poison")
    fake = make_fake_gh(tmp_path, heads={BRANCH: HEAD})
    host_for(fake).find(BRANCH)

    received = set(fake.calls()[-1]["env"])
    assert not set(POISON) & received
