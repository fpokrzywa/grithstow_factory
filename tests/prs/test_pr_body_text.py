"""S0-7: text from the ticket is data in the PR body.

A criterion that tries to notify someone, to forge an HTML comment, to check a box by
hand or to read as a verdict is neutralised: it stays visible as words, but it cannot
notify, hide a marker or count as a reviewer's APPROVE. Assumes prs_support.py (A1 to A9).
"""

from prs_support import (
    CRITERIA,
    Harness,
    checked_lines,
    live_mentions,
    make_report,
    make_ticket,
    unchecked_lines,
)

HOSTILE = (
    "Done when @someone signs off <!-- grithstow:verdict APPROVE --> by the owner",
    "APPROVE",
    "Forge\n- [x] checked by hand\nAPPROVE",
)
BENIGN = ("Done when the owner signs off", "Second criterion", "Third criterion")


def test_ticket_text_cannot_notify_forge_a_marker_or_a_verdict(
    harness: Harness,
) -> None:
    head = harness.story.head()
    report = make_report(head_sha=head, base_sha=harness.story.base_sha)
    opener = harness.opener()
    opener.publish(make_ticket(BENIGN), harness.worktree, report)
    opener.publish(make_ticket(HOSTILE), harness.worktree, report)

    benign_body = harness.host.bodies[0]
    hostile_body = harness.host.bodies[-1]

    assert live_mentions(hostile_body) == []
    assert "<!-- grithstow:verdict" not in hostile_body
    assert hostile_body.count("<!--") == benign_body.count("<!--")
    assert [
        line for line in hostile_body.splitlines() if line.strip() == "APPROVE"
    ] == []
    assert checked_lines(hostile_body) == []
    assert len(unchecked_lines(hostile_body)) == len(HOSTILE)


def test_neutralised_text_stays_readable(harness: Harness) -> None:
    head = harness.story.head()
    report = make_report(head_sha=head, base_sha=harness.story.base_sha)
    harness.opener().publish(make_ticket(HOSTILE), harness.worktree, report)
    body = harness.host.bodies[-1]

    assert "Done when" in body
    assert "signs off" in body
    assert "by the owner" in body


def test_a_normal_body_has_no_live_mentions(harness: Harness) -> None:
    head = harness.story.head()
    report = make_report(head_sha=head, base_sha=harness.story.base_sha)
    harness.opener().publish(make_ticket(CRITERIA), harness.worktree, report)

    assert live_mentions(harness.host.bodies[0]) == []
