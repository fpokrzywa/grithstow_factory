"""P1-fix S9-N1 and S9-N9: a CHANGES verdict is a valid result, and the prompt says how to answer.

A reviewer that asks for changes marks the criteria it could not confirm with ok false.
That verdict (with its blocking items) is posted and returned, the job stays in REVIEWING
for the loop to send the story back to BUILDING, and it is never BLOCKED. An APPROVE
still needs every criterion ok true and no blocking items. The prompt asks for the bare
JSON object, with no code fence. Helpers: review_kit.py. No model runs.

Assumptions (the orchestrator logs them):
F1. A CHANGES verdict lists every ticket criterion exactly once, with ok true or false.
F2. The prompt wording is not fixed. It must say the answer is the bare JSON and name the
    code fence (or Markdown) in a negative sentence; the test looks for that shape.
F3. RunLoop already accepts a CHANGES verdict with ok false criteria (its own check only
    asks for blocking items), so no loop case is added here.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

import pytest
from review_kit import (
    BOTH,
    Call,
    Reply,
    Responder,
    VerdictLike,
    approve,
    marker,
    open_rig,
    parse_spec,
    payload,
    review_error,
    run_result,
)

from grithstow.agents import Vendor
from grithstow.jobs import State
from grithstow.review import CriterionCheck
from grithstow.tickets import Ticket

CLAUDE_BUILT = frozenset({Vendor.CLAUDE})
FINDING = "The second criterion is not met."
BLOCKING: list[dict[str, object]] = [
    {"n": 1, "file": "src/app.py", "line": 1, "why": FINDING}
]


def with_flags(ticket: Ticket, flags: tuple[bool, ...]) -> list[dict[str, object]]:
    return [
        {
            "criterion": text,
            "covered_by": ["tests/review/test_review_vendors.py::test_one"],
            "ok": ok,
        }
        for text, ok in zip(ticket.acceptance_criteria, flags, strict=True)
    ]


def failed_changes(
    ticket: Ticket, flags: tuple[bool, ...] = (False, False)
) -> Responder:
    def respond(call: Call) -> Reply:
        body = payload(
            call,
            ticket,
            verdict="CHANGES",
            blocking=BLOCKING,
            criteria=with_flags(ticket, flags),
        )
        return Reply(message=json.dumps(body))

    return respond


def criterion_flags(verdict: VerdictLike) -> list[bool]:
    return [cast("CriterionCheck", item).ok for item in verdict.criteria]


# ---- S9-N1: CHANGES with a failed criterion is a valid CHANGES ---------------------------


def test_changes_with_every_criterion_failed_is_returned(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=failed_changes(rig.ticket))
        verdicts = rig.review(runners, CLAUDE_BUILT)
        assert [v.verdict for v in verdicts] == ["CHANGES"]
        assert len(verdicts[0].blocking) == 1
        assert criterion_flags(verdicts[0]) == [False, False]


def test_changes_with_one_criterion_failed_is_returned(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=failed_changes(rig.ticket, (True, False)))
        verdicts = rig.review(runners, CLAUDE_BUILT)
        assert [v.verdict for v in verdicts] == ["CHANGES"]
        assert criterion_flags(verdicts[0]) == [True, False]


def test_changes_with_a_failed_criterion_needs_no_retry(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=failed_changes(rig.ticket))
        rig.review(runners, CLAUDE_BUILT)
        assert len(runners[Vendor.CODEX].calls) == 1


def test_changes_with_a_failed_criterion_does_not_block_the_job(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=failed_changes(rig.ticket))
        rig.review(runners, CLAUDE_BUILT)
        assert rig.job().state is State.REVIEWING
        assert not rig.blocked()


def test_changes_with_a_failed_criterion_is_posted_with_its_findings(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=failed_changes(rig.ticket))
        rig.review(runners, CLAUDE_BUILT)
        comments = rig.comments()
        assert len(comments) == 1
        assert "CHANGES" in comments[0]
        assert FINDING in comments[0]
        assert "codex" in marker(comments[0])
        assert rig.head in marker(comments[0])


def test_both_reviewers_one_asking_for_changes(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(
            claude=approve(rig.ticket), codex=failed_changes(rig.ticket)
        )
        verdicts = rig.review(runners, BOTH)
        by_vendor = {v.reviewer: v.verdict for v in verdicts}
        assert by_vendor == {Vendor.CLAUDE: "APPROVE", Vendor.CODEX: "CHANGES"}
        assert len(rig.comments()) == 2
        assert not rig.blocked()


def test_parse_accepts_changes_with_failed_criteria(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        spec = parse_spec(Vendor.CODEX)
        body = {
            "schema_version": 1,
            "story_id": rig.ticket.id,
            "head_sha": rig.head,
            "nonce": "n" * 24,
            "reviewer": "codex",
            "model": spec.model,
            "verdict": "CHANGES",
            "blocking": BLOCKING,
            "criteria": with_flags(rig.ticket, (False, False)),
            "notes": [],
        }
        result = run_result(spec, json.dumps(body), head=rig.head, base=rig.wt.base_sha)

        verdict = rig.reviewer(rig.runners()).parse(
            result, nonce="n" * 24, head_sha=rig.head
        )

        assert verdict.verdict == "CHANGES"
        assert criterion_flags(verdict) == [False, False]


# ---- controls: what stays a non-approval --------------------------------------------------


def test_approve_with_a_failed_criterion_is_not_an_approval(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        flagged = approve(rig.ticket, criteria=with_flags(rig.ticket, (True, False)))
        runners = rig.runners(codex=flagged)
        with pytest.raises(review_error()):
            rig.review(runners, CLAUDE_BUILT)
        assert rig.blocked()
        assert len(runners[Vendor.CODEX].calls) == 2
        assert not any("APPROVE" in comment for comment in rig.comments())


def test_changes_without_blocking_items_is_not_valid(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        empty = approve(
            rig.ticket,
            verdict="CHANGES",
            blocking=[],
            criteria=with_flags(rig.ticket, (False, False)),
        )
        runners = rig.runners(codex=empty)
        with pytest.raises(review_error()):
            rig.review(runners, CLAUDE_BUILT)
        assert rig.blocked()


def test_changes_with_a_criterion_missing_is_not_valid(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        short = approve(
            rig.ticket,
            verdict="CHANGES",
            blocking=BLOCKING,
            criteria=with_flags(rig.ticket, (False, False))[:1],
        )
        runners = rig.runners(codex=short)
        with pytest.raises(review_error()):
            rig.review(runners, CLAUDE_BUILT)
        assert rig.blocked()


def test_a_clean_approve_is_still_an_approval(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        verdicts = rig.review(rig.runners(), CLAUDE_BUILT)
        assert [v.verdict for v in verdicts] == ["APPROVE"]
        assert criterion_flags(verdicts[0]) == [True, True]


# ---- S9-N9: the prompt asks for the bare JSON object --------------------------------------

NO_FENCE = re.compile(
    r"(?:no|not|never|without|do not|don't)\b[^.\n]{0,60}"
    r"(?:code fence|code block|fenced|markdown|backtick|```)",
    re.IGNORECASE,
)


def first_prompt(tmp_path: Path) -> str:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        rig.review(runners, CLAUDE_BUILT)
        return runners[Vendor.CODEX].calls[0].prompt


def test_prompt_says_to_answer_with_the_bare_json_object(tmp_path: Path) -> None:
    prompt = first_prompt(tmp_path)
    assert "bare" in prompt.lower(), "the prompt does not ask for the bare JSON"
    assert "json" in prompt.lower()


def test_prompt_forbids_a_code_fence(tmp_path: Path) -> None:
    prompt = first_prompt(tmp_path)
    assert NO_FENCE.search(prompt), "the prompt does not forbid a code fence"


def test_prompt_itself_is_not_written_in_a_fence(tmp_path: Path) -> None:
    prompt = first_prompt(tmp_path)
    assert "```" not in prompt
