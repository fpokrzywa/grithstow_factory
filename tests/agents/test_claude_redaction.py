"""S0-5 acceptance: a secret made at run time never reaches the stored transcript or the result.

The key is built here from parts at run time, so this file never spells a working
secret. The fake prints it in an assistant line and in its final result. The stored
transcript and final_message must not contain it, and the recorded sha256 must be the
hash of the file as stored.
"""

from __future__ import annotations

import secrets
import string
from pathlib import Path

from agent_support import (
    PROMPT,
    STORY,
    Harness,
    agent_spec,
    branch_head,
    result_step,
    say,
    sha256_file,
    write_step,
)

from grithstow.agents import RunStatus


def runtime_key() -> str:
    """An Anthropic-shaped key assembled from parts, new on every run."""
    alphabet = string.ascii_letters + string.digits + "_-"
    body = "".join(secrets.choice(alphabet) for _ in range(93))
    return "sk-" + "ant-api03-" + body + "AA"


def test_runtime_secret_is_redacted_from_transcript_and_result(
    harness: Harness,
) -> None:
    key = runtime_key()
    body = key[len("sk-ant-api03-") : len("sk-ant-api03-") + 24]
    wt = harness.worktree()
    harness.set_plan(
        [
            write_step("src/app/feature.py", "x = 1\n"),
            say(f"the configured key is {key}"),
            result_step(f"finished; the key was {key}"),
        ]
    )

    result = harness.runner().run(agent_spec(), wt, PROMPT)

    assert result.status is RunStatus.OK
    assert result.final_message
    assert key not in result.final_message
    assert body not in result.final_message

    transcript = Path(result.transcript)
    assert transcript.is_file()
    stored = transcript.read_bytes().decode("utf-8")
    assert key not in stored
    assert body not in stored
    assert result.transcript_sha256 == sha256_file(transcript)

    head = branch_head(harness.repo, f"story/{STORY}")
    assert head == result.head_sha
