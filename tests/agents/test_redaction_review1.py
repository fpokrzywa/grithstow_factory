"""LR-fix review 1 (Claude T4): reproductions turned into tests by the orchestrator."""

import secrets
import string
import time

import pytest

from grithstow.agents.transcript import redact

_ALNUM = string.ascii_letters + string.digits


def _word(length: int) -> str:
    """A run-time value that starts with a letter: never a literal in source."""
    first = secrets.choice(string.ascii_letters)
    return first + "".join(secrets.choice(_ALNUM) for _ in range(length - 1))


def _padded(pad: str) -> str:
    return _word(12) + pad


PADDED_SHAPES = [
    pytest.param("password: {v}", "==", id="yaml-password-double-pad"),
    pytest.param("token: {v}", "=", id="yaml-token-single-pad"),
    pytest.param("client_secret: {v}", "==", id="yaml-client-secret"),
    pytest.param("API_TOKEN: {v} # base64", "==", id="upper-token-comment"),
    pytest.param("TOKEN: {v}", "=", id="upper-token"),
    pytest.param("password:{v}", "==", id="no-space"),
    pytest.param("apiKey: {v}", "=", id="camel-api-key"),
]


@pytest.mark.parametrize(("template", "pad"), PADDED_SHAPES)
def test_base64_padded_value_is_hidden(template: str, pad: str) -> None:
    value = _padded(pad)
    out = redact(template.format(v=value))
    assert value not in out
    assert value.rstrip("=") not in out
    assert "[REDACTED]" in out


SINGLE_PAD_SHAPES = [
    pytest.param("refresh_token: {v}= expires", id="pad-then-word"),
    pytest.param("secret: {v}= rotated", id="secret-pad-then-word"),
    pytest.param("token: {v}=, next", id="pad-then-comma"),
    pytest.param("token: {v}=\tfoo", id="pad-then-tab"),
    pytest.param("token:{v}=next", id="pad-then-letters"),
    pytest.param("password: {v}=x", id="pad-then-letter"),
    pytest.param("secret: abc={v}", id="value-with-inner-equals"),
    pytest.param("password: user=admin{v}", id="value-key-value"),
]


@pytest.mark.parametrize("template", SINGLE_PAD_SHAPES)
def test_value_with_inner_equals_is_hidden(template: str) -> None:
    # Review 2: `: NAME =` without a space before `=` is not a type annotation.
    value = _word(14)
    out = redact(template.format(v=value))
    assert value not in out
    assert "[REDACTED]" in out


STILL_SECRET = [
    pytest.param("password={v}", id="env-bare-word"),
    pytest.param('password = "{v}"', id="quoted-plain"),
    pytest.param('password: str = "{v}"', id="annotated-quoted"),
    pytest.param("export GITHUB_TOKEN={v}", id="export-env"),
]


@pytest.mark.parametrize("template", STILL_SECRET)
def test_real_secret_values_stay_hidden(template: str) -> None:
    value = _word(14)
    out = redact(template.format(v=value))
    assert value not in out
    assert "[REDACTED]" in out


CODE_LINES = [
    pytest.param('password: ""', id="empty-quoted"),
    pytest.param('password = "x"', id="one-char-quoted"),
    pytest.param("password: str = ''", id="annotated-empty"),
    pytest.param(
        "def check(password: str = DEFAULT) -> bool:", id="default-identifier"
    ),
    pytest.param("token: str = Field(...)", id="annotated-call"),
    pytest.param(
        "passwordField: HTMLInputElement = document.getElementById('pw')",
        id="annotated-dotted-call",
    ),
]


@pytest.mark.parametrize("line", CODE_LINES)
def test_ordinary_code_is_not_redacted(line: str) -> None:
    assert redact(line) == line


SCAN_INPUTS = [
    pytest.param("tokenA", id="camel-token"),
    pytest.param("passwordX", id="camel-password"),
    pytest.param("secretB_", id="secret-underscore"),
]


@pytest.mark.parametrize("unit", SCAN_INPUTS)
def test_redact_stays_fast_on_long_adversarial_names(unit: str) -> None:
    # About 100 KB: linear work takes milliseconds; the quadratic pattern of
    # attempt 1 took well over ten seconds here.
    text = unit * (100_000 // len(unit))
    start = time.perf_counter()
    redact(text)
    assert time.perf_counter() - start < 2.0
