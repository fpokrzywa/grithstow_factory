"""NH-fix: reviewer text that matches a digest term is redacted like a plain term.

The words are made-up ones and the digest is computed here with hashlib.

Interface assumed (the builder implements it): review.host.clean_text and
review.host.sanitize take the digests as a third argument named `digests`, a tuple of
64-character lowercase hex strings, empty by default:
    clean_text(text, terms, digests=()) -> str
    sanitize(verdict, terms, digests=()) -> Verdict
The reviewer reads forbidden_source_digests from the denylist.yaml next to its routing file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import cast

import yaml
from review_kit import (
    ROUTING_PATH,
    Rig,
    approve,
    open_rig,
)

from grithstow.agents import Vendor
from grithstow.gates.matching import term_parts
from grithstow.review import Blocking, CriterionCheck, CrossVendorReviewer, Verdict
from grithstow.review.host import clean_text, sanitize

WORD = "quorblex"
OTHER = "vantrel"
DIGEST = hashlib.sha256(WORD.encode("utf-8")).hexdigest()
TERMS = (term_parts(OTHER),)
REDACTED = "[REDACTED]"
CLAUDE_BUILT = frozenset({Vendor.CLAUDE})

clean = cast("Callable[..., str]", clean_text)
sanitized = cast("Callable[..., Verdict]", sanitize)


def test_clean_text_redacts_text_with_a_digest_term() -> None:
    assert clean(f"copied from {WORD}", TERMS, digests=(DIGEST,)) == REDACTED


def test_clean_text_redacts_by_the_one_word_rule() -> None:
    for text in ("QuorblexClient", "quorblex2", "quorblex_utils", "quorblex-core"):
        assert clean(text, TERMS, digests=(DIGEST,)) == REDACTED, text


def test_clean_text_keeps_text_that_only_looks_like_the_term() -> None:
    for text in ("quorblexy", "xquorblex", "quorblex123", "Looks fine."):
        assert clean(text, TERMS, digests=(DIGEST,)) == text, text


def test_clean_text_keeps_the_text_when_the_digest_is_absent() -> None:
    assert clean(f"copied from {WORD}", TERMS) == f"copied from {WORD}"


def test_clean_text_still_redacts_a_plain_term_beside_digests() -> None:
    assert clean(f"from {OTHER}", TERMS, digests=(DIGEST,)) == REDACTED


def make_verdict(text: str) -> Verdict:
    return Verdict(
        schema_version=1,
        story_id="S0-9",
        head_sha="a" * 40,
        nonce="n" * 24,
        reviewer=Vendor.CODEX,
        model="m",
        verdict="CHANGES",
        blocking=(Blocking(n=1, file=f"{text}.py", line=1, why=f"uses {text}"),),
        criteria=(CriterionCheck(criterion="c", covered_by=(text, "ok"), ok=True),),
        notes=(text, "Looks fine."),
    )


def test_sanitize_redacts_every_reviewer_field_with_a_digest_term() -> None:
    verdict = sanitized(make_verdict(WORD), TERMS, digests=(DIGEST,))

    assert verdict.blocking[0].file == REDACTED
    assert verdict.blocking[0].why == REDACTED
    assert verdict.criteria[0].covered_by == (REDACTED, "ok")
    assert verdict.notes == (REDACTED, "Looks fine.")


def test_sanitize_leaves_a_verdict_without_the_term_alone() -> None:
    original = make_verdict("fine")

    assert sanitized(original, TERMS, digests=(DIGEST,)) == original


def reviewer_with_denylist(
    rig: Rig, folder: Path, denylist: dict[str, object]
) -> CrossVendorReviewer:
    folder.mkdir()
    routing = folder / "routing.yaml"
    routing.write_bytes(ROUTING_PATH.read_bytes())
    (folder / "denylist.yaml").write_text(yaml.safe_dump(denylist), encoding="utf-8")
    runners = rig.runners(
        codex=approve(
            rig.ticket,
            verdict="CHANGES",
            notes=[f"This was copied from {WORD}.", "Looks fine."],
            blocking=[
                {"n": 1, "file": "a.py", "line": 2, "why": f"QuorblexClient {OTHER}"}
            ],
        )
    )
    return CrossVendorReviewer(
        runners=runners, host=rig.host, store=rig.store, routing=routing
    )


def test_the_reviewer_redacts_a_digest_term_from_the_comment_and_the_verdict(
    tmp_path: Path,
) -> None:
    denylist: dict[str, object] = {
        "forbidden_sources": [OTHER],
        "forbidden_source_digests": [DIGEST],
    }
    with open_rig(tmp_path / "rig") as rig:
        reviewer = reviewer_with_denylist(rig, tmp_path / "config", denylist)

        (verdict,) = reviewer.review(rig.ticket, rig.wt, rig.pr, CLAUDE_BUILT)

        (comment,) = rig.comments()
        assert WORD not in comment.casefold()
        assert DIGEST not in comment
        assert OTHER not in comment.casefold()
        assert verdict.notes == (REDACTED, "Looks fine.")
        assert verdict.blocking[0].why == REDACTED


def test_the_reviewer_keeps_the_text_when_the_digest_is_not_listed(
    tmp_path: Path,
) -> None:
    denylist: dict[str, object] = {"forbidden_sources": [OTHER]}
    with open_rig(tmp_path / "rig") as rig:
        reviewer = reviewer_with_denylist(rig, tmp_path / "config", denylist)

        (verdict,) = reviewer.review(rig.ticket, rig.wt, rig.pr, CLAUDE_BUILT)

        assert verdict.notes == (f"This was copied from {WORD}.", "Looks fine.")


def test_the_reviewer_works_with_a_digest_only_denylist(tmp_path: Path) -> None:
    denylist: dict[str, object] = {
        "forbidden_sources": [],
        "forbidden_source_digests": [DIGEST],
    }
    with open_rig(tmp_path / "rig") as rig:
        reviewer = reviewer_with_denylist(rig, tmp_path / "config", denylist)

        (verdict,) = reviewer.review(rig.ticket, rig.wt, rig.pr, CLAUDE_BUILT)

        assert verdict.notes == (REDACTED, "Looks fine.")


def test_a_cached_verdict_is_redacted_again_when_the_denylist_grows(
    tmp_path: Path,
) -> None:
    with open_rig(tmp_path / "rig") as rig:
        first = reviewer_with_denylist(
            rig, tmp_path / "config-before", {"forbidden_sources": [OTHER]}
        )
        (cached,) = first.review(rig.ticket, rig.wt, rig.pr, CLAUDE_BUILT)
        assert WORD in " ".join(cached.notes).casefold()
        (before,) = rig.comments()
        assert WORD in before.casefold()

        second = reviewer_with_denylist(
            rig,
            tmp_path / "config-after",
            {"forbidden_sources": [OTHER], "forbidden_source_digests": [DIGEST]},
        )
        (verdict,) = second.review(rig.ticket, rig.wt, rig.pr, CLAUDE_BUILT)

        assert verdict.notes == (REDACTED, "Looks fine.")
        assert verdict.blocking[0].why == REDACTED
        assert all(WORD not in comment.casefold() for comment in rig.comments()[1:])
        assert WORD not in rig.comments()[-1].casefold()
