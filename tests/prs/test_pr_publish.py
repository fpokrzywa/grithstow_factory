"""S0-7 publish: one draft PR per story, resumable, refused unless green.

Interface and assumptions: prs_support.py (A1 to A9). Each test runs in tmp_path against
a bare local remote and a LocalPrHost folder, except the draft-refusal test, which runs
GhPrHost against the fake gh.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from prs_support import (
    BASE_REF,
    BRANCH,
    CRITERIA,
    FACTORY_MARKERS,
    LOCAL_GATES,
    PRODUCT,
    PRODUCT_REPORT,
    REPO,
    STORY,
    STORY_TEXT,
    TICKET_URL,
    Harness,
    PushSpy,
    RecordingHost,
    checked_lines,
    commit_file,
    gate_line_has,
    gate_results,
    make_fake_gh,
    make_harness,
    make_report,
    make_story_repos,
    make_ticket,
    make_worktree,
    unchecked_lines,
    write,
)

from grithstow.gates import GateReport
from grithstow.prs import GhPrHost, PrError, PullRequest, StoryPrOpener

ADDED = "A fourth criterion"


def publish(harness: Harness, criteria: tuple[str, ...] = CRITERIA) -> PullRequest:
    ticket, report = harness.green(criteria)
    return harness.opener().publish(ticket, harness.worktree, report)


def test_green_report_opens_one_draft_pr_for_the_branch(harness: Harness) -> None:
    head = harness.story.head()
    pr = publish(harness)

    assert harness.spy.pushes == [BRANCH]
    assert harness.spy.remote_sha(harness.worktree) == head
    assert len(harness.host.opened) == 1
    assert pr.draft is True
    assert pr.base_branch == BASE_REF
    assert pr.head_branch == BRANCH
    assert pr.head_sha == head
    assert pr.state == "open"
    assert STORY in harness.host.titles[0]

    found = harness.host.find(BRANCH)
    assert found is not None
    assert found.ref == pr.ref


def test_body_links_the_ticket_and_holds_the_qa_stub(harness: Harness) -> None:
    publish(harness)
    body = harness.host.bodies[0]

    assert STORY in body
    assert TICKET_URL in body
    assert "MEDIUM" in body
    assert checked_lines(body) == []
    boxes = unchecked_lines(body)
    assert len(boxes) == len(CRITERIA)
    for criterion in CRITERIA:
        assert any(criterion in box for box in boxes)
    for gate in LOCAL_GATES:
        assert gate_line_has(body, gate, "pass"), gate


def test_publishing_again_updates_the_same_pr(harness: Harness) -> None:
    first = publish(harness)
    second = publish(harness, (*CRITERIA, ADDED))

    assert second.ref == first.ref
    assert len(harness.host.opened) == 1
    assert harness.host.updates == 1
    assert len(harness.host.bodies) == 2
    updated = harness.host.bodies[-1]
    boxes = unchecked_lines(updated)
    assert len(boxes) == len(CRITERIA) + 1
    assert any(ADDED in box for box in boxes)
    assert len(harness.spy.pushes) == 1  # the same head is not pushed again


def test_a_new_commit_moves_the_pr_head(harness: Harness) -> None:
    first = publish(harness)
    new_head = commit_file(
        harness.story.worktree,
        "src/grithstow/prs/story.py",
        "VALUE = 2\n",
        "S0-7: second change",
    )
    report = make_report(head_sha=new_head, base_sha=harness.story.base_sha)
    second = harness.opener().publish(make_ticket(), harness.worktree, report)

    assert second.ref == first.ref
    assert second.head_sha == new_head
    assert len(harness.host.opened) == 1
    assert harness.spy.pushes == [BRANCH, BRANCH]
    assert harness.spy.remote_sha(harness.worktree) == new_head


def test_killed_between_push_and_open_resumes_to_one_pr(harness: Harness) -> None:
    head = harness.story.head()
    harness.host.fail_next_open = RuntimeError("killed")
    with pytest.raises(RuntimeError, match="killed"):
        publish(harness)

    assert harness.spy.remote_sha(harness.worktree) == head  # the push landed
    assert harness.host.opened == []

    pr = publish(harness)
    assert [opened.ref for opened in harness.host.opened] == [pr.ref]
    assert harness.spy.pushes == [BRANCH]  # the resumed publish did not push again


def test_killed_after_open_before_update_still_leaves_one_pr(harness: Harness) -> None:
    first = publish(harness)
    harness.host.fail_next_update = RuntimeError("killed")
    with pytest.raises(RuntimeError, match="killed"):
        publish(harness, (*CRITERIA, ADDED))

    second = publish(harness, (*CRITERIA, ADDED))
    assert second.ref == first.ref
    assert len(harness.host.opened) == 1
    assert harness.host.updates == 1
    assert ADDED in harness.host.bodies[-1]


def _failing_gate(h: Harness) -> GateReport:
    return make_report(
        head_sha=h.story.head(),
        base_sha=h.story.base_sha,
        results=gate_results(failing="lint"),
        passed=False,
        blocked=("lint: the lint gate failed",),
    )


def _partial(h: Harness) -> GateReport:
    return make_report(
        head_sha=h.story.head(),
        base_sha=h.story.base_sha,
        results=gate_results(gates=("lint", "types")),
        passed=False,
    )


def _passed_over_red(h: Harness) -> GateReport:
    return make_report(
        head_sha=h.story.head(),
        base_sha=h.story.base_sha,
        results=gate_results(failing="tests"),
        passed=True,
    )


def _ci_stage(h: Harness) -> GateReport:
    return make_report(head_sha=h.story.head(), base_sha=h.story.base_sha, stage="ci")


def _base_head(h: Harness) -> GateReport:
    return make_report(head_sha=h.story.base_sha, base_sha=h.story.base_sha)


def _other_story(h: Harness) -> GateReport:
    return make_report(
        head_sha=h.story.head(), base_sha=h.story.base_sha, story_id="S0-5"
    )


def _missing_story(h: Harness) -> GateReport:
    return make_report(head_sha=h.story.head(), base_sha=h.story.base_sha, story_id="")


def _uncommitted_tracked(h: Harness) -> GateReport:
    write(h.story.worktree / "README.md", "changed but not committed\n")
    return make_report(head_sha=h.story.head(), base_sha=h.story.base_sha)


def _uncommitted_untracked(h: Harness) -> GateReport:
    write(h.story.worktree / "scratch.txt", "not added\n")
    return make_report(head_sha=h.story.head(), base_sha=h.story.base_sha)


REFUSALS: list[object] = [
    pytest.param(_failing_gate, id="report_did_not_pass"),
    pytest.param(_partial, id="partial_report"),
    pytest.param(_passed_over_red, id="passed_flag_over_a_red_gate"),
    pytest.param(_ci_stage, id="stage_other_than_local"),
    pytest.param(_base_head, id="head_is_not_the_branch_head"),
    pytest.param(_other_story, id="another_stories_report"),
    pytest.param(_missing_story, id="missing_story_id"),
    pytest.param(_uncommitted_tracked, id="uncommitted_tracked_change"),
    pytest.param(_uncommitted_untracked, id="uncommitted_untracked_file"),
]


@pytest.mark.parametrize("prepare", REFUSALS)
def test_refused_publish_pushes_nothing_and_opens_nothing(
    harness: Harness, prepare: Callable[[Harness], GateReport]
) -> None:
    report = prepare(harness)
    with pytest.raises(PrError):
        harness.opener().publish(make_ticket(), harness.worktree, report)

    assert harness.spy.pushes == []
    assert harness.spy.remote_sha(harness.worktree) is None
    assert harness.host.open_calls == 0
    assert harness.host.find(BRANCH) is None


def test_product_body_carries_ticket_text_and_no_factory_paths(tmp_path: Path) -> None:
    harness = make_harness(tmp_path, project=PRODUCT)
    report = make_report(
        head_sha=harness.story.head(),
        base_sha=harness.story.base_sha,
        project=PRODUCT_REPORT,
    )
    harness.opener().publish(make_ticket(), harness.worktree, report)
    body = harness.host.bodies[0]

    assert STORY in body
    assert STORY_TEXT in body
    for criterion in CRITERIA:
        assert criterion in body
    assert TICKET_URL not in body
    for marker in FACTORY_MARKERS:
        assert marker not in body, marker
    for gate in LOCAL_GATES:
        assert gate_line_has(body, gate, "pass"), gate


def test_refused_draft_opens_a_normal_pr_titled_as_draft(tmp_path: Path) -> None:
    story = make_story_repos(tmp_path)
    head = story.head()
    fake = make_fake_gh(tmp_path, heads={BRANCH: head}, draft_refused=True)
    spy = PushSpy(story.remote)
    host = RecordingHost(GhPrHost(REPO, program=fake.launcher, timeout_s=30.0))
    opener = StoryPrOpener(spy, host, ticket_url=TICKET_URL, remote_sha=spy.remote_sha)
    worktree = make_worktree(story)

    pr = opener.publish(
        make_ticket(),
        worktree,
        make_report(head_sha=head, base_sha=story.base_sha),
    )

    assert pr.draft is True
    created = fake.created_prs()
    assert len(created) == 1
    assert created[0]["title"].startswith("[draft] ")
    assert STORY in created[0]["title"]
    assert created[0]["isDraft"] is False

    again = opener.publish(
        make_ticket((*CRITERIA, ADDED)),
        worktree,
        make_report(head_sha=head, base_sha=story.base_sha),
    )
    assert again.ref == pr.ref
    assert again.draft is True
    assert len(fake.created_prs()) == 1
    assert fake.count("pr edit") == 1
