"""LR-fix acceptance (S5-N8 and the no-over-redaction rule).

AC2 (S5-N8): a secret value written in a camelCase name, with punctuation or spaces, or
under a typed annotation, is gone from redact()'s output and from the stored transcript.
Each value is built at run time from random parts, so this file never spells a secret.

AC3: strings the adapter must read back unchanged stay unchanged: model names, story
ids, the commit message the runner builds, and ordinary code lines.
"""

from __future__ import annotations

import secrets
import string
from collections.abc import Callable
from pathlib import Path

import pytest
from agent_support import (
    PROMPT,
    Harness,
    agent_spec,
    result_step,
    say,
    write_step,
)

from grithstow.agents import RunStatus
from grithstow.agents.transcript import redact

REDACTED = "[REDACTED]"
ALNUM = string.ascii_letters + string.digits
MODEL_NAMES = (
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-haiku-5-5",
    "gpt-6.2-sol",
    "gpt-6.2-astra",
    "gpt-6-luna",
)
STORY_IDS = (*(f"S0-{number}" for number in range(1, 11)), "LR-fix", "P1-fix")
CODE_LINES = (
    "tokenizer = AutoTokenizer",
    "max_tokens: int = 4096",
    'secretary: str = "Alice"',
    'password_hash_algorithm = "sha256"',
)


def plain_value() -> str:
    """Sixteen letters and digits, new on every run."""
    return "".join(secrets.choice(ALNUM) for _ in range(16))


def punctuated_value() -> str:
    """A password with @, ! and # in it, joined from parts at run time."""
    return "P" + secrets.token_hex(3) + "@ss" + "!w0rd#" + secrets.token_hex(2) + "x"


def spaced_value() -> str:
    """A quoted password that holds spaces, joined from parts at run time."""
    return "Pw" + secrets.token_hex(2) + "@ss w0rd!" + secrets.token_hex(2)


@pytest.mark.parametrize(
    ("template", "make_value"),
    [
        pytest.param("refreshToken={v}", plain_value, id="camel-refresh-token"),
        pytest.param('"clientSecret": "{v}"', plain_value, id="camel-client-secret"),
        pytest.param("secretAccessKey: {v}", plain_value, id="camel-secret-access-key"),
        pytest.param("apiKey={v}", plain_value, id="camel-api-key"),
        pytest.param('accessToken: "{v}"', plain_value, id="camel-access-token"),
        pytest.param("password={v}", punctuated_value, id="punctuated-password"),
        pytest.param('password: "{v}"', spaced_value, id="quoted-spaced-password"),
        pytest.param(
            'const token: string = "{v}"', plain_value, id="typescript-const-token"
        ),
        pytest.param(
            "let clientSecret: string = '{v}'",
            plain_value,
            id="typescript-let-client-secret",
        ),
        pytest.param(
            'password: str = "{v}"', plain_value, id="python-annotated-password"
        ),
    ],
)
def test_secret_value_is_hidden_by_redact(
    template: str, make_value: Callable[[], str]
) -> None:
    value = make_value()
    assert len(value) >= 8

    text = redact(template.format(v=value))

    assert value not in text
    assert REDACTED in text


def test_camel_and_typed_secrets_are_absent_from_the_stored_transcript(
    harness: Harness,
) -> None:
    camel = plain_value()
    typed = plain_value()
    harness.set_plan(
        [
            write_step("src/app/feature.py", "x = 1\n"),
            say(f"secretAccessKey: {camel}"),
            say(f'const token: string = "{typed}"'),
            result_step("finished the feature"),
        ]
    )

    result = harness.runner().run(agent_spec(), harness.worktree(), PROMPT)

    assert result.status is RunStatus.OK
    stored = Path(result.transcript).read_text(encoding="utf-8")
    assert camel not in stored
    assert typed not in stored
    assert REDACTED in stored


@pytest.mark.parametrize("name", MODEL_NAMES)
def test_model_name_passes_through_unchanged(name: str) -> None:
    assert redact(name) == name


@pytest.mark.parametrize("story", STORY_IDS)
def test_story_id_passes_through_unchanged(story: str) -> None:
    assert redact(story) == story


def test_runner_commit_message_passes_through_unchanged() -> None:
    message = (
        "Implement story S0-5\n\n"
        "Story: S0-5\n"
        "Built-By: claude/claude-sonnet-5-5\n"
        "Attempt: 1"
    )

    assert redact(message) == message


@pytest.mark.parametrize("line", CODE_LINES)
def test_ordinary_code_line_passes_through_unchanged(line: str) -> None:
    assert redact(line) == line
