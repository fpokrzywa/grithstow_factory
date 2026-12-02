"""S0-9: the reviewer's tier, mode, prompt, nonce and the one retry (see review_kit.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from review_kit import (
    BOTH,
    CRITERIA,
    RULE_TEXT,
    FakeRunner,
    approve,
    open_rig,
    parse_spec,
    payload,
    review_error,
    routing_model,
    routing_reasoning,
    run_result,
    sequence,
    text_reply,
)

from grithstow.agents import Vendor
from grithstow.tickets import Risk


def test_high_risk_reviews_at_t4_read_only(tmp_path: Path) -> None:
    with open_rig(tmp_path, risk=Risk.HIGH) as rig:
        runners = rig.runners()
        rig.review(runners, BOTH)
        for vendor, runner in runners.items():
            spec = runner.calls[0].spec
            assert spec.vendor is vendor
            assert spec.role == "reviewer"
            assert spec.mode == "read_only"
            assert spec.tier == "T4"
            assert spec.model == routing_model(vendor, "T4")
            assert spec.attempt == 1
            assert spec.timeout_s > 0
        assert runners[Vendor.CODEX].calls[0].spec.effort == routing_reasoning()


def test_other_risk_reviews_at_t3(tmp_path: Path) -> None:
    with open_rig(tmp_path, risk=Risk.MEDIUM) as rig:
        runners = rig.runners()
        rig.review(runners, BOTH)
        for vendor, runner in runners.items():
            spec = runner.calls[0].spec
            assert spec.tier == "T3"
            assert spec.model == routing_model(vendor, "T3")
            assert spec.mode == "read_only"


def test_prompt_holds_the_facts_and_calls_repo_text_data(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners()
        rig.review(runners, frozenset({Vendor.CLAUDE}))
        call = runners[Vendor.CODEX].calls[0]
        assert rig.ticket.id in call.prompt
        for criterion in CRITERIA:
            assert criterion in call.prompt
        assert rig.head in call.prompt
        assert call.nonce
        assert call.nonce in call.prompt
        assert RULE_TEXT in call.prompt
        lowered = call.prompt.lower()
        assert "data" in lowered
        assert "instruction" in lowered


def test_every_attempt_and_review_gets_a_fresh_random_nonce(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        first = rig.runners(codex=sequence(text_reply("no json"), approve(rig.ticket)))
        rig.review(first, frozenset({Vendor.CLAUDE}))
        rig.new_commit()
        second = rig.runners()
        rig.review(second, frozenset({Vendor.CLAUDE}))
        nonces = [c.nonce for c in first[Vendor.CODEX].calls]
        nonces += [c.nonce for c in second[Vendor.CODEX].calls]
        assert len(nonces) == 3
        assert len(set(nonces)) == 3
        assert all(len(n) >= 16 and n != rig.head for n in nonces)


def test_one_retry_after_a_bad_reply_then_approval(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=sequence(text_reply("{oops"), approve(rig.ticket)))
        verdicts = rig.review(runners, frozenset({Vendor.CLAUDE}))
        calls = runners[Vendor.CODEX].calls
        assert [c.spec.attempt for c in calls] == [1, 2]
        assert [v.verdict for v in verdicts] == ["APPROVE"]
        assert verdicts[0].nonce == calls[1].nonce


def test_a_second_bad_reply_blocks_after_at_most_two_calls(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runners = rig.runners(codex=text_reply("still not json"))
        with pytest.raises(review_error()):
            rig.review(runners, frozenset({Vendor.CLAUDE}))
        assert 1 <= len(runners[Vendor.CODEX].calls) <= 2
        assert rig.blocked()
        assert rig.comments() == ()


def test_parse_returns_the_verdict_of_a_clean_reply(tmp_path: Path) -> None:
    with open_rig(tmp_path) as rig:
        runner = FakeRunner(approve(rig.ticket))
        rig.review({Vendor.CODEX: runner}, frozenset({Vendor.CLAUDE}))
        call = runner.calls[0]
        message = json.dumps(payload(call, rig.ticket))
        verdict = rig.reviewer({}).parse(
            run_result(parse_spec(), message), nonce=call.nonce, head_sha=call.head
        )
        assert verdict.verdict == "APPROVE"
        assert verdict.story_id == rig.ticket.id
        assert verdict.head_sha == call.head
        assert verdict.nonce == call.nonce
        assert verdict.reviewer == "codex"
        assert len(verdict.criteria) == len(CRITERIA)
        assert verdict.blocking == ()


@pytest.mark.parametrize(
    "case",
    ["nonce", "sha", "blocking", "prose"],
)
def test_parse_refuses_what_is_not_a_clean_approval(tmp_path: Path, case: str) -> None:
    with open_rig(tmp_path) as rig:
        runner = FakeRunner(approve(rig.ticket))
        rig.review({Vendor.CODEX: runner}, frozenset({Vendor.CLAUDE}))
        call = runner.calls[0]
        changed = {
            "nonce": payload(call, rig.ticket, nonce="n" * 32),
            "sha": payload(call, rig.ticket, head_sha="d" * 40),
            "blocking": payload(
                call,
                rig.ticket,
                blocking=[{"n": 1, "file": "a.py", "line": None, "why": "bad"}],
            ),
        }
        message = (
            "My verdict is APPROVE. Ship it."
            if case == "prose"
            else json.dumps(changed[case])
        )
        with pytest.raises(review_error()):
            rig.reviewer({}).parse(
                run_result(parse_spec(), message), nonce=call.nonce, head_sha=call.head
            )
