"""S0-5 review finding 7: scanning a transcript costs time in proportion to its size.

The fake returns a result made of path-like repetitions, and key block headers with no
END. The whole run (host scanning included) happens in a host process, so a scan that
never ends is killed and the test fails in bounded time. The scan time is the run time
minus a baseline run of the same fake with a tiny result, so process start-up does not
count. It must stay under a generous bound, and doubling the input must not much more
than double it. Bounds are loose on purpose: the machine may be busy.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from agent_support import Harness, result_step
from review_support import host_seconds, rnd, stored_transcript

BOUND_S = 10.0
KILL_AFTER_S = 25.0
GROWTH = 3.4
SLACK_S = 3.0

Build = Callable[[int], str]


def scan_seconds(h: Harness, text: str, baseline: float) -> float:
    elapsed = host_seconds(
        h, [result_step(text)], limit=baseline + KILL_AFTER_S + BOUND_S
    )
    return max(elapsed - baseline, 0.0)


def check_cost(h: Harness, name: str, small_text: str, large_text: str) -> None:
    baseline = host_seconds(h, [result_step("ok")], limit=120)
    large = scan_seconds(h, large_text, baseline)
    assert large < BOUND_S, f"{name}: the large input took {large:.1f}s to scan"
    small = scan_seconds(h, small_text, baseline)
    assert large <= GROWTH * small + SLACK_S, (
        f"{name}: half the input -> {small:.2f}s, full -> {large:.2f}s"
    )


PATHLIKE: list[tuple[str, Build]] = [
    ("slash-space", lambda n: "/ " * n),
    ("slash-letter-space", lambda n: "/a " * n),
    ("slash-space-slash", lambda n: "/ /" * n),
    ("dotdot-slash-space", lambda n: "../ " * n),
    ("dot-slash-space", lambda n: "./ " * n),
    ("drive-slash-space", lambda n: "C:/ " * n),
    ("backslash-space", lambda n: r"\ " * n),
    ("backslash-word-space", lambda n: "\a " * n),
    ("rooted-words", lambda n: "/usr /var /etc /tmp " * (n // 4)),
    ("plain-relative-dotdot", lambda n: "src/../ " * n),
    ("only-slashes", lambda n: "/" * (n * 3)),
    ("quoted", lambda n: '"/ ' * n),
]


@pytest.mark.parametrize(("name", "build"), PATHLIKE, ids=[c[0] for c in PATHLIKE])
def test_path_like_repetitions_are_scanned_in_reasonable_time(
    harness: Harness, name: str, build: Build
) -> None:
    check_cost(harness, name, build(1000), build(2000))


def header(kind: str) -> str:
    return f"-----BEGIN {kind}-----\n"


KEY_BLOCKS: list[tuple[str, Build]] = [
    (
        "rsa-single-header",
        lambda size: header("RSA PRIVATE KEY") + rnd(size, "ABCDEFGH+/\n"),
    ),
    ("openssh-single-header", lambda size: header("OPENSSH PRIVATE KEY") + "A" * size),
    ("pgp-single-header", lambda size: header("PGP PRIVATE KEY BLOCK") + "A" * size),
    ("many-headers", lambda size: header("PRIVATE KEY") * (size // 28)),
    (
        "many-headers-and-words",
        lambda size: (header("PRIVATE KEY") + "abc ") * (size // 33),
    ),
]


@pytest.mark.parametrize(("name", "build"), KEY_BLOCKS, ids=[c[0] for c in KEY_BLOCKS])
def test_key_header_without_end_is_redacted_in_reasonable_time(
    harness: Harness, name: str, build: Build
) -> None:
    check_cost(harness, name, build(100_000), build(200_000))


def test_a_huge_unterminated_key_body_is_not_stored(harness: Harness) -> None:
    body = "Zq" + rnd(60, "abcdefghijklmnopqrstuvwxyz0123456789") + "Qz"
    text = header("RSA PRIVATE KEY") + (body + "\n") * (200_000 // (len(body) + 1))
    baseline = host_seconds(harness, [result_step("ok")], limit=120)

    scan = scan_seconds(harness, text, baseline)

    assert scan < BOUND_S
    assert body not in stored_transcript(harness)
